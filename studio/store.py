from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .common import DATA, Hold, fresh_id, now, standard_service_tier, write, yaml_file

DONE = {"proved", "refuted", "stopped"}
WAIT = {"paused", "clarify", "blocked", "unresolved","error"}
TITLES = {"queued":"等待调度", "running":"研究中", "paused":"已暂停", "clarify":"待确认定义",
          "blocked":"等待恢复","error":"运行异常", "unresolved":"尚未解决", "proved":"已证明", "refuted":"已证伪", "stopped":"已结束"}
RECORDS = ["01_问题", "02_文献", "03_数学证明", "04_Lean证明", "05_计算程序", "06_计算证书",
           "07_证明依赖", "08_研究记录", "09_独立审计"]


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Store:
    def __init__(self, root=DATA):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root/"研究.sqlite3"
        with self.conn() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, created TEXT, title TEXT,
                  question TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', revision INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS events(n INTEGER PRIMARY KEY AUTOINCREMENT, pid TEXT, at TEXT,
                  actor TEXT, text TEXT, payload TEXT);
                CREATE INDEX IF NOT EXISTS by_project ON events(pid,n);
                CREATE TABLE IF NOT EXISTS steps(pid TEXT, key TEXT, value TEXT NOT NULL, PRIMARY KEY(pid,key));
                CREATE TABLE IF NOT EXISTS knowledge(name TEXT PRIMARY KEY, pid TEXT, category TEXT,
                  statement TEXT, body TEXT NOT NULL);
            """)

    @contextmanager
    def conn(self):
        db = sqlite3.connect(self.db, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def directory(self, pid):
        if not self.project(pid):
            raise KeyError(pid)
        return self.root/"课题"/pid

    def project(self, pid):
        with self.conn() as db:
            row = db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
            return dict(row) if row else None

    def projects(self):
        with self.conn() as db:
            return [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY created DESC,id DESC")]

    def create(self, question, attachments=(), task=None, foreground=False, runtime=None, *, service_tier=None):
        question = question.strip()
        if not question:
            raise ValueError("请输入数学问题。")
        service_tier = standard_service_tier(service_tier)
        pid = fresh_id()
        folder = self.root/"课题"/pid
        from .literature import attach
        folder.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="psf-intake-",dir=self.root) as staging:
            draft=Path(staging)/pid
            for name in RECORDS: (draft/name).mkdir(parents=True)
            write(draft/"01_问题"/"原始问题.txt", question)
            if task: yaml_file(draft/"01_问题"/"给定任务.yaml", task)
            for name,data in attachments: attach(draft,name,data)
            with self.conn() as db:
                db.execute("INSERT INTO projects(id,created,title,question,status) VALUES(?,?,?,?,?)",
                           (pid, now(), question.splitlines()[0][:90], question, "running" if foreground else "queued"))
                if runtime: db.execute("INSERT INTO steps VALUES(?,?,?)",(pid,"runtime",encode(runtime)))
                db.execute("INSERT INTO steps VALUES(?,?,?)",(pid,"service_tier",encode(service_tier)))
                self._event(db,pid,"研究者",question,{"kind":"problem"})
                draft.rename(folder)
        return pid

    def _event(self, db,pid,actor,text,data):
        db.execute("INSERT INTO events(pid,at,actor,text,payload) VALUES(?,?,?,?,?)",
                   (pid,now(),actor,text,encode(data)))

    def event(self,pid,actor,text,data=None):
        with self.conn() as db:
            self._event(db,pid,actor,text,data or {})

    def events(self,pid,after=0):
        with self.conn() as db:
            return [{**dict(r),"payload":json.loads(r["payload"])} for r in
                    db.execute("SELECT n,at,actor,text,payload FROM events WHERE pid=? AND n>? ORDER BY n",
                               (pid,after))]

    def step(self,pid,key,default=None):
        with self.conn() as db:
            row=db.execute("SELECT value FROM steps WHERE pid=? AND key=?", (pid,key)).fetchone()
            return json.loads(row[0]) if row else default

    def save(self,pid,key,value):
        with self.conn() as db:
            db.execute("INSERT INTO steps VALUES(?,?,?) ON CONFLICT(pid,key) DO UPDATE SET value=excluded.value",
                       (pid,key,encode(value)))

    def save_plan(self,pid,key,plan,text,payload):
        """Checkpoint a Pilot plan and publish its route event once, in one transaction."""
        with self.conn() as db:
            added=db.execute("INSERT OR IGNORE INTO steps VALUES(?,?,?)",(pid,key,encode(plan)))
            if added.rowcount:
                self._event(db,pid,"Pilot",text,payload)

    def state(self,pid,status,reason="",allowed=("running",)):
        with self.conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT status FROM projects WHERE id=?", (pid,)).fetchone()
            if not row or row[0] not in allowed:
                return False
            db.execute("UPDATE projects SET status=?,reason=? WHERE id=?", (status,reason,pid))
            self._event(db,pid,"控制器",reason or TITLES[status],{"status":status})
            return True

    def input(self,pid,text):
        text=text.strip()
        if not text: raise ValueError("请填写补充内容。")
        with self.conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT status FROM projects WHERE id=?", (pid,)).fetchone()
            if not row or row[0] in DONE: raise ValueError("该研究已经结束。")
            db.execute("UPDATE projects SET revision=revision+1 WHERE id=?", (pid,))
            self._event(db,pid,"研究者",text,{"kind":"note"})
        if row[0]=="clarify": self.state(pid,"queued","已收到定义说明",("clarify",))

    def notes(self,pid):
        return [r["text"] for r in self.events(pid) if r["payload"].get("kind")=="note"]

    def catalog(self):
        with self.conn() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT body FROM knowledge ORDER BY rowid")]

    def publish(self,pid,entry,record_local=False):
        item={**entry,"project":pid}
        with self.conn() as db:
            db.execute("BEGIN IMMEDIATE")
            previous=db.execute("SELECT body FROM knowledge WHERE name=?",(item['name'],)).fetchone()
            if previous and json.loads(previous[0])['declaration']!=item['declaration']: raise ValueError('可信库名称冲突。')
            for name in item['dependencies']:
                if not db.execute('SELECT 1 FROM knowledge WHERE name=?',(name,)).fetchone():
                    raise ValueError('可信库缺少依赖。'+name)
            db.execute('INSERT OR IGNORE INTO knowledge VALUES(?,?,?,?,?)',
                       (item['name'],pid,item['category'],item['statement'],encode(item)))
            if record_local:
                row=db.execute("SELECT value FROM steps WHERE pid=? AND key='admitted'",(pid,)).fetchone()
                admitted=json.loads(row[0]) if row else []
                if not any(x["name"]==entry["name"] for x in admitted):
                    db.execute("INSERT OR REPLACE INTO steps VALUES(?,?,?)",(pid,"admitted",encode([*admitted,entry])))
            if not previous:
                self._event(db,pid,'知识库','引理通过 Lean 独立重建，已入库。',{'name':item['name'],'statement':item['statement']})

    def finish(self,pid,status,entries,report):
        with self.conn() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT status FROM projects WHERE id=?", (pid,)).fetchone()[0]!="running":
                raise Hold("等待恢复后提交审计结果。")
            for item in entries:
                entry={**item,"project":pid}
                previous=db.execute("SELECT body FROM knowledge WHERE name=?", (entry["name"],)).fetchone()
                if previous and json.loads(previous[0])["declaration"]!=entry["declaration"]:
                    raise RuntimeError("可信库声明名称冲突。")
                db.execute("INSERT OR IGNORE INTO knowledge VALUES(?,?,?,?,?)",
                           (entry["name"],pid,entry["category"],entry["statement"],encode(entry)))
            db.execute("UPDATE projects SET status=?,reason=? WHERE id=?", (status,report,pid))
            self._event(db,pid,"控制器",report,{"status":status,"trusted":[x["name"] for x in entries]})
