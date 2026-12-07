# 一期核心回归

从仓库根目录执行 `tests/run-core.sh`，依次运行 Python 回归与纯 Node 契约。

新工作区先执行 `python3 -m venv .venv`，再用 `.venv/bin/python -m pip install -r requirements.txt pytest` 安装 Python 依赖，再运行 `npm --prefix web ci` 安装 Node 依赖。运行环境需要 Git、Node、npm、curl 和 restic。

建库与同步对照直接读取 `tests/fixtures/historical/` 中固定的旧版源码。在含内部历史的仓库可用 `git show 8cc602c4:server/app/core/database.py | cmp - tests/fixtures/historical/database_8cc602c4.py` 和 `git show 50da5ded:scripts/sync/mirrorlib.py | cmp - tests/fixtures/historical/mirrorlib_50da5ded.py` 验证字节一致。

全量扩展回归运行前先下载或安装 restic，并用 `restic version` 确认可运行。macOS 会在 `PATH` 找不到时尝试使用 `~/Library/Application Support/Biliup/bin/restic`。也可执行 `BILI_RESTIC_BIN=/absolute/path/to/restic tests/run-core.sh`。

- `python -m pytest -q tests/test_core_regression.py` 复跑一期合拢基线的 445 个断言点和真实后端启动检查，并补充 103 个同步断言点、后台权限、动画收件及发布通道合同。Pytest 中一个测试项可含多个断言点。
- `npm --prefix web test` 运行账户、插件分 P 跳转、动画播放器和视频库契约。
- 脚本默认优先使用仓库根目录的 `.venv/bin/python`，子命令也优先从该环境查找 Python。可用 `PYTHON` 显式选择解释器。如果系统 pytest 和应用依赖分属两个环境，可分别用 `BILIUP_PYTEST`、`BILIUP_TEST_PYTHON` 指定可执行文件。
- 测试使用独立的合成数据库、Unix socket 和本地生成的动画包。真实 Core 账户、VPS 推送和历史业务快照的验收记录以基线标签和冷归档为准。
- `node --test tests/extension/*-test.mjs` 运行插件契约，也由一键入口执行。
- 一键入口会用建库基线对照空库和合成旧库。若要对照真实冷快照，可运行 `BILIUP_M0_SCHEMA_ARCHIVE=/absolute/path/to/app.db .venv/bin/python -m pytest -q -s tests/test_m0_schema.py`。测试以只读方式打开已完整落盘的快照，并在临时副本比较基线和当前版本。

## 发布通道固定版本专项

发布通道根据 SHA-256 校验部署侧脚本。仓库内同名文件与部署侧锁定版本字节不同。已有离线原件时，在测试 Python 环境执行以下专项。测试只加载原件、核对帮助参数和脚本语法，并在临时目录验证拷贝。

```sh
BILIUP_RELEASE_PINNED_SOURCE=/path/to/production_sources \
python tests/unit_cases/release_channel.py PinnedChannelTests
```

原件目录根应有 `restic_backup.py`，其 `scripts/` 下应有 `shared_build.py`、`release_assets.py` 和 `release_remote.sh`。
