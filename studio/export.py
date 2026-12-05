from .common import write, yaml_file


def proof_package(folder,kernel,deps):
    target=folder/"04_Lean证明"
    yaml_file(target/"已用引理.yaml",deps)
    write(target/"lean-toolchain","leanprover/lean4:v4.19.0\n")
    write(target/"lakefile.toml",'name = "PSFAudit"\nversion = "0.1.0"\n\n[[require]]\nname = "mathlib"\n'
          'git = "https://github.com/leanprover-community/mathlib4.git"\nrev = "'+kernel.pins["mathlib"]+'"\n')
    write(target/"复核.md","在本目录使用 Lean 4.19.0 和 Git 执行以下命令。首次下载依赖需要联网。\n\n"
          "```powershell\nlake update\nlake exe cache get\nlake env lean Proof.lean\n```\n\n"
          "终端给出最终声明的传递公理与直接依赖。本机已有固定版本缓存，也可用工作台的 verify 命令复核。\n")
