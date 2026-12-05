# PSF 数学研究工作台

PSF 把自然语言数学问题转为可复验的证明任务。Pilot 澄清题意、研究证明或反例路线，并独立核对结论。Sailor 形式化命题、编写 Lean 证明并处理编译反馈。工作台保存研究进度、已验证引理和审计记录，支持暂停、恢复和导出。

[查看 PSF 研究流程图](docs/workflow.md)

## Windows 安装与启动

需要 Python 3.13、Git、Elan 和已经登录 ChatGPT 的 Codex。研究调用使用 `gpt-6.2-astra`，账号需要有对应模型和推理档位的访问权限。Lean 和 mathlib 版本固定在 `lean/`。

在仓库根目录打开 PowerShell，安装依赖和 Lean 缓存。

```powershell
py -3.13 -m pip install -r requirements.txt
Push-Location lean
try { lake exe cache get } finally { Pop-Location }
```

安装后双击 `启动PSF.cmd`，或运行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1`。打开 [本机工作台](http://127.0.0.1:8772)，选择「新建研究」，输入题目后提交。已有与 `lean/lake-manifest.json` 完全匹配的预编译依赖时，可用环境变量 `PSF_LEAN_PROJECT` 指向该 Lake 工程。

运行数据默认保存在 `%LOCALAPPDATA%\PSF\data`。可在启动前通过 `PSF_DATA` 指定其他目录。Codex 使用运行者本机的登录配置，可选用 `PSF_CODEX` 指定 CLI 路径，或用 `PSF_CODEX_HOME` 指定独立的 Codex 配置目录。

需要复验使用自定义 Lean 库的历史课题时，可把 `PSF_LEAN_PRELUDE` 指向仓库外受信任的 Lean 文件。文件应使用一个顶级命名空间，供依赖其中声明的课题加载。

## 研究与复核

```powershell
py -3.13 psf.py submit "证明自然数加法的交换律" --wait
py -3.13 psf.py list
py -3.13 psf.py verify 课题编号
py -3.13 psf.py verify --folder "解压后的课题目录"
py -3.13 psf.py library-check
py -3.13 -B -m unittest discover -s tests -v
```

网页可查看 Pilot 和 Sailor 的进展、Lean 反馈、实际依赖和审计材料。`psf.py serve --port` 或 `start.ps1 -Port` 可指定本地监听端口。独立实例需使用单独的 `PSF_DATA`。

## 前端开发

浏览器从 `frontend/public` 加载静态资源。修改 `frontend/app.tsx`、`frontend/route-map.tsx` 或 `frontend/style.css` 后，用 Node.js 和 npm 重新构建。

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

框架源代码采用 [MIT 许可证](LICENSE)。前端第三方依赖见 [第三方许可](frontend/public/第三方许可.txt)。
