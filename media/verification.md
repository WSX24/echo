# 隔离环境复验记录

Windows，Python 3.10.11。以下路径将测试目录替换为 <checkout>。P4 仓库 git rev-parse HEAD 为 aa961175ba6040a17a0ec218578600426632d735，另有本次未提交修改。P3 使用 GitHub 7a4a024c0510afdd84893c4e0aeced6f343ea78b 源码归档的 server。测试目录以两个版本的文件组成，不是远端合并提交。

## 安装日志摘录

```text
PYTHONPATH unset
media.__file__ = <checkout>/media/__init__.py
install.log
Using media from this checkout
Resolved 100 packages in 9.80s
Installed 100 packages in 15.24s
 + fastapi==0.162.5
 + funasr==1.4.30
 + httpx2==2.14.0
 + playwright==1.66.1
 + pydantic==2.14.4
 + torch==2.6.0
httpx.log
Resolved 8 packages in 2.49s
Installed 2 packages in 43ms
 + httpx==0.29.0
ci-install.log
Using media from this checkout
Resolved 26 packages in 1.36s
Installed 26 packages in 1.33s
 + fastapi==0.162.5
 + httpx==0.29.0
 + playwright==1.66.1
 + pydantic==2.14.4
```

## 测试摘要

Playwright 默认需要 Chromium 1260。首次直接启动缺少该文件，3 项渲染失败。以下使用本机 Chromium 1248 的显式路径，未修改 P3 测试断言。ci 开头的文件来自本地仅安装 --test 依赖的第二个虚拟环境，并非 GitHub Actions 结果。

```text
unit.log
Ran 65 tests in 0.801s
OK
final.log
Ran 31 tests in 77.000s
OK
no-private.log
Ran 31 tests in 48.244s
OK (skipped=1)
ci-media.log
Ran 65 tests in 0.971s
OK
ci-public.log
Ran 31 tests in 22.154s
OK (skipped=1)
```

## 真实渲染

```text
worker: semantic_used=True fallback_reason=None
{'dedup_same_owner_and_isolation': True, 'authorized_sources': 3, 'clip': {'semantic_used': True, 'fallback_reason': None}, 'counts': [2, 3], 'dates': ['2026-11-02', '2026-11-03'], 'selected': [[38], [38], [45]], 'size': (2160, 4320), 'share_http': 200, 'images': 2, 'quotes': 3, 'checks_complete': True}
```

## 复验文件 SHA-256

```text
ab09ea641526f26689195abbcfa2893eb234308ed877e223854fa30a9c0f58b3  media/asr.py
f766dfa23b17daa5f535a2e15458a3e828daba31731d5b19cb068c5fd8026840  media/models.py
e0920369020dac86c90a60fd43dfef6adb2620c37fde0e9db6fc95f984c5e112  media/core.py
6a491dbac4f69f1449d91424a48b52a6fb604810b96832b21367ec4fb42229ff  server/journal.py
d7fc8a3b1c3b624ca917051376229d2a6b9270b416a0f980fa9690f6865dfa6d  server/worker.py
929325c70872816c16a9ed448d2393ab3927b3190743197cc8b87a48a786061c  server/templates/journal.html
```
