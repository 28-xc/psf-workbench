"""Regression tests for proof scope, exact certificates, state recovery and file boundaries."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import experiments, finite_search, field_ddt, smt
from studio.common import CallTimeout,digest,load_record,yaml_file
from studio.crew import Duty,repair_duty
from studio.engine import closure,closed_telescope,lemma_batches,run_lemma_graph
from studio.intake import formalize
from studio.kernel import Kernel,fragment,referenced_context
from studio.model import Reply,ask,completed_reply
from studio.processes import wait_for_reply
from studio.review import session_evidence
from studio.scheduling import PrioritySlots, is_priority_proof, verification_slot
from studio.server import close_orphaned_calls,project_lock,safe_file
from studio.store import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name))
        self.id=self.store.create("原题",attachments=[("定义.txt","定义".encode())])

    def test_restart_pause_notes_and_cursor(self):
        s=self.store
        self.assertTrue(s.state(self.id,"running",allowed=("queued",)))
        s.save(self.id,"frozen",{"statement":"∀ n : Nat, n = n"})
        n=s.events(self.id)[-1]["n"]
        s.state(self.id,"paused")
        s.input(self.id,"从组合路线继续")
        fresh=Store(Path(self.tmp.name))
        self.assertEqual(fresh.project(self.id)["status"],"paused")
        self.assertEqual(fresh.notes(self.id),["从组合路线继续"])
        self.assertEqual(fresh.step(self.id,"frozen")["statement"],"∀ n : Nat, n = n")
        self.assertTrue(all(e["n"]>n for e in fresh.events(self.id,n)))
        self.assertFalse(fresh.state(self.id,"proved"))
        self.assertTrue(fresh.state(self.id,"queued",allowed=("paused",)))
        plan={"routes":[{"method":"归纳法"}]}
        for store in (s,fresh):
            store.save_plan(self.id,"round-1",plan,"规划路线",plan)
        self.assertEqual(len([e for e in fresh.events(self.id) if e["payload"]==plan]),1)

    def test_one_worker_and_safe_files(self):
        lock=project_lock(self.store,self.id)
        try: self.assertIsNone(project_lock(self.store,self.id))
        finally: lock.close()
        root=self.store.directory(self.id)
        with self.assertRaises(FileNotFoundError): safe_file(root,"../../研究.sqlite3")
        self.assertEqual(safe_file(root,"01_问题/原始问题.txt").read_text(encoding="utf-8"),"原题")

    def test_orphaned_call_reconciliation_preserves_finished_receipts(self):
        folder=self.store.directory(self.id)/"08_研究记录"/"模型调用"
        active=folder/"lost"/"调用.yaml"
        finished=folder/"done"/"调用.yaml"
        yaml_file(active,{"status":"running","role":"Sailor","instance":"test","attempt":1})
        yaml_file(finished,{"status":"completed","role":"Pilot","instance":"done","attempt":1})
        original=finished.read_bytes()
        self.assertTrue(close_orphaned_calls(self.store,self.id))
        self.assertEqual(load_record(active)["status"],"interrupted")
        self.assertEqual(finished.read_bytes(),original)
        self.assertFalse(close_orphaned_calls(self.store,self.id))

    def test_consuming_verified_snapshot(self):
        def lemma(n,deps):
            return dict(name=n,category="测试",statement="True",declaration=n,dependencies=deps)
        x,y=lemma("a",[]),lemma("b",["a"])
        with self.assertRaises(ValueError): self.store.publish(self.id,y)
        self.store.publish(self.id,x)
        self.store.publish(self.id,y)
        self.assertEqual([r["name"] for r in closure(["b"],self.store.catalog())],["a","b"])
        with self.assertRaises(ValueError): closure(["a"],[lemma("a",["b"]),lemma("b",["a"])])

    def test_completed_call_recovery(self):
        path=Path(self.tmp.name)
        events=[{"type":"thread.started","thread_id":"abc"},
                {"type":"item.completed","item":{"type":"agent_message","text":'{"proof":"by rfl"}'}}]
        def save(): (path/"CLI.log").write_text("\n".join(map(json.dumps,events)),encoding="utf-8")
        save()
        self.assertIsNone(completed_reply(path))
        events.append({"type":"turn.completed","usage":{"output_tokens":7}})
        save()
        with patch("studio.model.turn_config",return_value={"model":"test","effort":"max"}):
            self.assertEqual(completed_reply(path)[-1],{"proof":"by rfl"})


class MathsTests(unittest.TestCase):
    def test_timed_out_planner_reuses_its_notes_and_extends_only_its_own_call(self):
        attempts = []
        def expire(cmd, prompt, output, errors, env, cwd, limit):
            attempts.append((prompt.decode(), limit))
            event = {"type":"item.completed", "item":{"type":"agent_message", "text":"partial case A"}}
            output.write((json.dumps(event) + "\n").encode())
            raise subprocess.TimeoutExpired(cmd, limit - .1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = (root, "round-2", Duty.PLAN, "planner", "original question", {"required":["routes"]}, lambda *args: None)
            with patch("studio.model.locate_codex", return_value=["unused"]), \
                 patch("studio.model.subscription", return_value={}), \
                 patch("studio.model.scratch_dir", return_value=root), \
                 patch("studio.model.call_process", side_effect=expire):
                with self.assertRaisesRegex(CallTimeout, "30 分钟"):
                    ask(*args)
                receipt = next(root.glob("08_研究记录/模型调用/*/调用.yaml"))
                old = load_record(receipt)
                # Read an interrupted receipt recorded by the previous release.
                old.pop("interruption_kind")
                old.pop("time_limit_seconds")
                old["error"] = "本次统筹研究路线超过 29 分钟，已保存尝试。"
                yaml_file(receipt, old)
                with self.assertRaisesRegex(CallTimeout, "60 分钟"):
                    ask(*args)
                with self.assertRaisesRegex(CallTimeout, "30 分钟"):
                    ask(*args, service_tier="priority")
            self.assertEqual([limit for _,limit in attempts], [1800,3600,1800])
            self.assertIn("partial case A", attempts[1][0])
            self.assertEqual(attempts[0][0], attempts[2][0])
            self.assertEqual(load_record(receipt.parent/"尝试-01"/"调用.yaml"), old)
            self.assertEqual(load_record(receipt)["interruption_kind"], "deadline")

    def test_resume_reuses_completed_answer_only_with_matching_configuration(self):
        duty=Duty.PROOF
        schema={"required":["proof"]}
        workshop={"name":"exampleGoal"}
        assignment={**duty.describe(),"instance":"example","requested_service_tier":"priority"}
        signature=digest([assignment,"original",schema,workshop])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            record=root/"08_研究记录"/"模型调用"/("proof-"+signature[:14])/"调用.yaml"
            yaml_file(record,{**assignment,"status":"completed","signature":signature,"thread":"sample",
                              "requested_model":duty.model,"requested_effort":duty.effort,
                              "runtime":{"model":duty.model,"effort":duty.effort}})
            yaml_file(record.with_name("回复.yaml"),{"proof":"by trivial"})
            with patch("studio.model.locate_codex",side_effect=AssertionError("model call")):
                args=(root,"proof",duty,"example","with scratch",schema,lambda *args:None)
                reply=ask(*args,workshop=workshop,service_tier="priority",original_prompt="original")
                self.assertEqual(reply.receipt,record)
                standard=ask(*args,workshop=workshop,service_tier="default",original_prompt="original")
                self.assertEqual(standard.receipt,record)
                self.assertEqual(load_record(record)["requested_service_tier"],"priority")
                with self.assertRaisesRegex(AssertionError,"model call"):
                    ask(*args,workshop={"name":"otherGoal"},service_tier="priority",original_prompt="original")

    def test_lean_context_keeps_transitive_dependencies_and_legacy_scope(self):
        root = {"name":"base", "declaration":"theorem base : True := trivial", "dependencies":[]}
        extra = {"name":"extra", "declaration":"theorem extra : True := trivial", "dependencies":[]}
        middle = {"name":"middle", "declaration":"theorem middle : True := by exact?", "dependencies":["base"]}
        legacy = {"name":"old", "declaration":"theorem old : True := by exact?"}
        context = [root, extra, middle, legacy]
        self.assertEqual(referenced_context(context, "by exact middle"), [root,middle])
        self.assertEqual(referenced_context(context, "by exact old"), context)
        self.assertEqual(referenced_context(context, "by exact middleName"), [])

    def test_finite_field_and_smt(self):
        cert=field_ddt.evaluate(4,5,0x13)
        self.assertEqual(cert["differential_uniformity"],4)
        self.assertTrue(field_ddt.verify(cert))
        cert["ddt_nonzero"][0][0]+=1
        self.assertFalse(field_ddt.verify(cert))
        with self.assertRaises(ValueError): field_ddt.evaluate(4,5,0x15)
        plan={"variables":[{"name":"x","low":0,"high":4}],"hypothesis":"x > 0","conclusion":"x*x > x"}
        answer=smt.witness(plan)
        if answer["status"]!="unavailable":
            self.assertEqual(answer["witness"],{"x":1})
            self.assertTrue(answer["checked"])
            cert={**finite_search.run(plan),"smt":answer}
            self.assertTrue(finite_search.verify(cert))
            cert["smt"]={**answer,"witness":{"x":0}}
            self.assertFalse(finite_search.verify(cert))

    def test_exact_certificates_and_corruption(self):
        for kind in ("balance","bent","derivative_balance","walsh"):
            cert=experiments.search(2,kind)
            self.assertTrue(experiments.verify(cert))
            cert["satisfying"]+=1
            self.assertFalse(experiments.verify(cert))
        c=experiments.search(2,"balance")
        self.assertEqual((c["tables"],c["satisfying"],c["failing"],c["witness"]["values"]),(16,6,10,[0,0,0,0]))
        plan={"variables":[{"name":"x","low":-3,"high":3}],"hypothesis":"x != 0","conclusion":"x*x > x","meaning":"test"}
        d=finite_search.run(plan)
        self.assertEqual(d["witness"],{"x":1})
        self.assertTrue(finite_search.verify(d))
        d["witness"]={"x":2}
        self.assertFalse(finite_search.verify(d))
        with self.assertRaises(ValueError): finite_search.run({**plan,"hypothesis":"unavailable(x)"})

    def test_frozen_telescope_and_local_decl_gate(self):
        self.assertEqual(closed_telescope("(f : ℕ → ℕ) (a : ℕ) : f a = f a"),"∀ (f : ℕ → ℕ) (a : ℕ), f a = f a")
        for bad in ("by sorry","by admit","by exact sorryAx _ true"):
            with self.assertRaises(ValueError): fragment(bad,True)

    def test_real_kernel_accepts_target_rejects_false_target(self):
        k=Kernel()
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            a,_=k.check(p/"good","psf_test_id","∀ n : Nat, n = n","by intro n; rfl",[])
            self.assertIsNotNone(a)
            multiline="let f : Nat → Nat := fun x =>\n  x + 0\n∀ n, f n = n"
            layout,log=k.check(p/"layout","psf_let_layout",multiline,"by exact fun _ => rfl",[])
            self.assertIsNotNone(layout,log)
            b,log=k.check(p/"bad","psf_test_id","∀ n : Nat, n = 0","by intro n; rfl",[])
            self.assertIsNone(b)
            self.assertIn("error",log)


class CrewTests(unittest.TestCase):
    def test_progress_extends_priority_calls_but_reconnection_messages_do_not(self):
        clock = [0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"CLI.log"
            def simulate(events):
                prompts = []
                class Child:
                    args = ["test"]
                    def communicate(self, prompt, timeout):
                        prompts.append(prompt)
                        clock[0] += timeout
                        kind = next(events)
                        if kind == "end":
                            return
                        output.write((json.dumps({"type":kind})+"\n").encode())
                        output.flush()
                        raise subprocess.TimeoutExpired(self.args, timeout)
                with path.open("wb") as output, patch("studio.processes.time.monotonic", side_effect=lambda:clock[0]):
                    wait_for_reply(Child(), b"original", output, 10, True)
                return prompts
            prompts = simulate(iter(["item.started","item.completed","end"]))
            self.assertEqual(prompts,[b"original",None,None])
            with self.assertRaises(subprocess.TimeoutExpired):
                simulate(iter(["error","end"]))

    @unittest.skipUnless(os.name == "nt", "Windows workbench")
    def test_lean_slot_is_shared_across_processes_and_reserves_a_priority_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data/"Lean调度.json").write_text(json.dumps({"shared_slots":1, "reserved_projects":["one"]}))
            ordinary = data/"课题"/"two"/"Proof.lean"
            priority = data/"课题"/"one"/"Proof.lean"
            probe = ("import sys\nfrom studio.scheduling import verification_slot\n"
                     "print('ready',flush=True)\nwith verification_slot(sys.argv[1], 5): print('entered')\n")
            with verification_slot(ordinary, 5):
                start = time.monotonic()
                with verification_slot(priority, 5):
                    self.assertLess(time.monotonic() - start, 1)
                child = subprocess.Popen([sys.executable,"-B","-c",probe,str(ordinary)],cwd=ROOT,
                                         stdout=subprocess.PIPE,text=True,creationflags=subprocess.CREATE_NO_WINDOW)
                self.addCleanup(child.stdout.close)
                self.addCleanup(child.wait, 8)
                self.assertEqual(child.stdout.readline().strip(), "ready")
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.wait(.15)
            self.assertEqual(child.wait(5), 0)
            self.assertEqual(child.stdout.read().strip(), "entered")

    def test_priority_uses_the_next_free_slot_and_keeps_standard_work_moving(self):
        slots = PrioritySlots(1)
        order = []
        threads = []
        def run(label, priority):
            with slots.take(priority):
                order.append(label)

        def enqueue(label, priority):
            thread = threading.Thread(target=run, args=(label, priority))
            threads.append(thread)
            thread.start()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                with slots.condition:
                    if len(slots.normal) + len(slots.priority) == len(threads):
                        return
                time.sleep(.005)
            self.fail("worker did not enter queue")

        with slots.take(False):
            enqueue("standard", False)
            for i in range(4):
                enqueue(i, True)
            self.assertEqual(order, [])
        for thread in threads:
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(order, [0, 1, 2, "standard", 3])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"课题"
            marker = root/"one"/"08_研究记录"/"运行诊断"/"优先调度.txt"
            marker.parent.mkdir(parents=True)
            marker.touch()
            self.assertTrue(is_priority_proof(root/"one"/"04_Lean证明"/"Proof.lean"))
            self.assertFalse(is_priority_proof(root/"two"/"04_Lean证明"/"Proof.lean"))

    def test_scope_precedes_encoding_and_resume_reuses_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp))
            pid=s.create("验证边界条件。")
            calls=[]
            def request(key,duty,instruction,inputs,schema,*,instance):
                calls.append(duty)
                if duty==Duty.SCOPE:
                    answer={"status":"ready" if inputs["user_notes"] else "clarify","meaning":"零的自反性",
                            "assumptions":"无","question":"边界取哪个值？","category":"算术",
                            "literature_needed":False,"literature_query":"","experiment":"none","variables":0}
                else:
                    self.assertEqual(inputs["scope"]["meaning"],"零的自反性")
                    answer={"statement":"(0 : Nat) = 0"}
                return Reply(answer,Path(tmp)/key)
            self.assertEqual(formalize(s,pid,request)["status"],"clarify")
            self.assertEqual(calls,[Duty.SCOPE])
            s.input(pid,"取自然数零，证明它等于自身。")
            draft=formalize(s,pid,request)
            self.assertEqual(draft["statement"],"(0 : Nat) = 0")
            self.assertEqual(formalize(s,pid,request),draft)
            self.assertEqual(calls,[Duty.SCOPE,Duty.SCOPE,Duty.FORMALIZE])

    def test_assignments_and_mixed_diagnostics(self):
        self.assertEqual({d.role for d in Duty},{"Pilot","Sailor"})
        self.assertEqual({d.model for d in Duty},{"gpt-6.2-astra"})
        self.assertEqual([d.effort for d in (Duty.PLAN,Duty.RESEARCH,Duty.KEY_PROOF,Duty.REVIEW)],["max"]*4)
        self.assertEqual([d.effort for d in (Duty.PROOF,Duty.READING,Duty.EXPERIMENT)],["xhigh"]*3)
        self.assertIs(repair_duty("x.lean:1:2: error: unexpected token ')'"),Duty.SYNTAX)
        self.assertIs(repair_duty("error: unexpected token ')'\nerror: unsolved goals"),Duty.REPAIR)
        self.assertIs(repair_duty("error: Unknown identifier Nat.nonexistent_theorem"),Duty.REPAIR)

    def test_independent_lemmas_and_old_serial_checkpoints(self):
        roots=[{"name":str(i),"depends_on":[]} for i in range(7)]
        dependent={"name":"join","depends_on":["0","6"]}
        first,second=lemma_batches([dependent,*roots])
        self.assertCountEqual(first,roots)
        self.assertEqual(second,[dependent])
        old=[{"name":"a"},{"name":"b"}]
        self.assertEqual(list(lemma_batches(old)),[[old[0]],[old[1]]])
        with self.assertRaises(ValueError):
            list(lemma_batches([{"name":"a","depends_on":["a"]}]))
        with self.assertRaises(ValueError):
            list(lemma_batches([{"name":"a","depends_on":["missing"]}]))

    def test_ready_child_runs_while_unrelated_lemma_is_pending(self):
        from threading import Event
        child_ran=Event()
        plan=[{"name":n,"depends_on":d} for n,d in
              (("slow",[]),("ready",[]),("child",["ready"]),("blocked",["slow"]))]
        def prove(lemma):
            if lemma["name"]=="slow":
                self.assertTrue(child_ran.wait(5))
                raise CallTimeout("deadline")
            self.assertNotEqual(lemma["name"],"blocked")
            if lemma["name"]=="child": child_ran.set()
            return ""
        failures=run_lemma_graph(plan,prove,2)
        self.assertEqual(len(failures),2)
        self.assertTrue(any("blocked" in message and "slow" in message for message in failures))

    def test_audit_is_a_different_real_thread(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            proof={"proof":"by rfl","argument":"自反性"}
            report={"proof":"由自反性。","scope":"等式","remaining":""}
            verdict={"verdict":"aligned","reason":"命题一致"}
            proposition="∀ n : Nat, n = n"
            def receipt(key,duty,thread,answer):
                target=root/"08_研究记录"/"模型调用"/key
                attempt=target/"尝试-01"
                attempt.mkdir(parents=True,exist_ok=True)
                events=[{"type":"thread.started","thread_id":thread},
                        {"type":"item.completed","item":{"type":"agent_message","text":json.dumps(answer)}},
                        {"type":"turn.completed","usage":{}}]
                (attempt/"CLI.log").write_text("\n".join(map(json.dumps,events)),encoding="utf-8")
                request={"fixed_proposition":proposition,"target":proposition,"compiled":proposition,"proof":proof["proof"],
                         "full_written_argument_to_review":report}
                (target/"提示.txt").write_text("instruction\n"+json.dumps(request),encoding="utf-8")
                yaml_file(target/"回复.yaml",answer)
                record=target/"调用.yaml"
                yaml_file(record,{"id":key,**duty.describe(),"thread":thread,"attempt":1,
                                  "status":"completed","requested_model":duty.model,"requested_effort":duty.effort,
                                  "runtime":{"model":duty.model,"effort":duty.effort}})
                return record
            receipt("route-final",Duty.KEY_PROOF,"proof-session",proof)
            writer=receipt("write-report",Duty.REPORT,"writer-session",report)
            review=receipt("semantic-audit",Duty.REVIEW,"review-session",verdict)
            args=(root,review,writer,proposition,proof["proof"],verdict,digest(report))
            self.assertEqual(len(session_evidence(*args)["authors"]),2)
            current=load_record(review)
            yaml_file(review,{**current,"runtime":{**current["runtime"],"model":"gpt-6-astra"}})
            with self.assertRaisesRegex(ValueError,"回执不符"):
                session_evidence(*args)
            yaml_file(review,current)
            for path in (root/"08_研究记录"/"模型调用").glob("*/调用.yaml"):
                old=load_record(path)
                old.pop("model")
                old["requested_model"]=old["runtime"]["model"]="gpt-6-astra"
                yaml_file(path,old)
            self.assertEqual(len(session_evidence(*args)["authors"]),2)
            other=receipt("another-goal",Duty.PROOF,"other-session",proof)
            (other.parent/"提示.txt").write_text(json.dumps({"fixed_proposition":"True"}),encoding="utf-8")
            self.assertEqual(len(session_evidence(*args)["proof_receipts"]),1)
            receipt("semantic-audit",Duty.REVIEW,"writer-session",verdict)
            with self.assertRaisesRegex(ValueError,"同一会话"):
                session_evidence(*args)
            receipt("semantic-audit",Duty.REVIEW,"review-session",verdict)
            yaml_file(review.parent/"回复.yaml",{**verdict,"reason":"修改过的意见"})
            with self.assertRaisesRegex(ValueError,"回执不符"):
                session_evidence(*args)


if __name__=="__main__": unittest.main()
