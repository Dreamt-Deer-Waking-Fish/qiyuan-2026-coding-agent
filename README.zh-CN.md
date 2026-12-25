# 仓库级自主功能开发智能体

首轮实现面向 Python 仓库。输入代码仓库和 UTF-8 需求，智能体可列出和搜索文件、分段读取、编辑代码、执行测试、根据失败继续修复。评测器从最终工作区提取 Git 补丁，在新副本运行真实 CLI。使用场景是验证一次跨文件功能改动有没有从用户入口生效，以及原先的行为有没有退化。[首轮实测记录](首轮实施记录.md)

## 本地复现

在项目目录打开 WSL2 Ubuntu，执行以下命令。Python 3.10 及以上、Git 和 Bash 即可运行回放。

```bash
./install.sh
python3 -B scripts/run_demo.py
python3 -B -m unittest discover -s tests -v
```

演示为已有 CSV、JSON 导出器添加 `--format jsonl`。回放先创建格式模块和公开测试。运行测试时 CLI 因漏注册返回 `invalid choice`，下一步编辑需在实际反馈中读到这个错误，才会继续修复。命令打印本次结果目录。可指定 `--output-dir` 为新的或空的目录，历次结果能分别留存。

| 结果目录内的文件 | 用途 |
|---|---|
| `result.json` | 运行模式、两个进程的退出码、功能及兼容性结果、耗时、任务与补丁校验值 |
| `agent/agent.log` | 逐行 JSON，记录模型/回放的动作、实际文件修改、可见测试反馈和退出原因 |
| `workspace/` | 智能体实际修改的仓库，在此可直接运行 `python3 record_export.py --format jsonl` 并通过标准输入传入记录数组 |
| `judge/changes.patch`、`judge/judge.json` | 可重放的改动、新功能逐项验收、原始回归和文件差异 |

Python 控制器与独立裁判使用标准库。首轮赠券使用量、现金支出均为零；演示中的模型动作为确定性录制。本地 HTTP 测试用于验证协议。指定模型的任务成功率、实际 token 和 GPU 耗时留待真机测量。

## 运行陌生仓库的任务

在隔离的 Linux 环境准备匹配的 InfiniLM、依赖和指定权重。设置 `INFINILM_MODEL_PATH`、`INFINILM_DEVICE` 和可选的端口，运行 `./start_model.sh` 后，在同环境另一个终端执行：

```bash
python3 -B -m coding_agent.probe
./run_agent.sh --repo-path /workspace/repo --task-file /workspace/task.md \
  --output-dir /workspace/output
```

默认通过 HTTP 调用自部署服务。控制器退出码 0 表示本地可见检查通过；2 表示输入有误，3 表示耗尽预算或没有进展，4 表示运行故障。新功能与兼容性由独立裁判另行判断。当前测试工具支持 Python 仓库内的脚本、模块与 unittest；工作区工具的路径约束不能代替操作系统隔离。该项目附带的独立裁判专用于 JSONL 样例。

## 算力与研究资料

- `python3 -B scripts/package_trial.py` 生成真机运行包、公开输入包与 SHA-256 清单。赛事券可用范围、权重和后端确认后才租卡。本地版本留有完整的真机准备和关机步骤。[部署说明](DEPLOYMENT.md)
- 本地已有的[初步项目方案](初步项目方案.md)与[方案依据与取舍](方案依据与取舍.md)记录了设计假设。赛事细则见[题面归档](赛题一_仓库级自主功能开发智能体_题面.md)，跨题资料可从[上一级项目首页](../README.md)进入。
