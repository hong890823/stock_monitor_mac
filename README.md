# macOS 股票监控

本仓库以 Python 菜单栏应用为主，包含行情、技术分析、选股观察、持仓管理、交易提醒与AI问答；另保留独立的A股/KOSPI监控脚本。

## 阅读入口

- **开发或让AI修改功能**：[项目总索引](docs/README.md) → 只读对应模块；协作约定见 [AGENTS.md](AGENTS.md)。
- **理解跨模块行为**：[关键流程与状态文件](docs/runtime-flows.md)。
- **运行测试或排查环境**：[开发验证指南](docs/development.md)。
- **使用功能**：[A股监控使用说明](A股监控使用说明.md)、[KOSPI监控使用说明](KOSPI监控使用说明.md)。
- **追溯历史**：[变更摘要](CHANGELOG.md)，再按需查日期归档；历史计划不代表当前行为。

菜单栏入口为 `stock_menubar.py::StockMenuBar`，`start_menubar.sh` 转交给 `stock start`。旧版 `start_astock_monitor.sh` 启动的是独立监控脚本，不是菜单栏程序。实际启动/停止会影响正在运行的监控，操作前先确认需求。

个人配置、持仓、交易账本及报告均与源码分开看待；不要把它们当作测试夹具或示例数据提交。完整功能导航只维护在 `docs/README.md`，本页不复制模块清单。
