# 参与贡献

## 环境

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev,mcp,cds,sci]"
```

Windows 激活命令：`.\.venv\Scripts\Activate.ps1`。

## 提交前

```bash
ruff check src tests
ruff format --check src tests
mypy src
python -m pytest -o addopts="" -m "not network"
```

外网用例标记为 `network`，默认不跑。

## 约定

- 不提交真实密钥、研究数据、数据库文件或本机绝对路径。
- 新增数据源前先读 [模块边界](docs/module-boundaries.md) 与 [决策记录](docs/decisions/)。
- 失败要显式报告；不要把"未验证"写成"通过"。
- 面向用户的文档用中文；标识符、命令与路径保持原文。

## Pull Request

- 说明改了什么、为什么、如何影响现有行为。
- 涉及行为变化时同步更新 `CHANGELOG.md` 与相关文档。
- 不要求 PR 附带真实数据源下载截图；用测试或本地模拟证明协议行为即可。

## 问题反馈

<https://github.com/Neiyako/ResearchDataHub/issues>
