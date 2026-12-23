# 医脉经纬 Chronexus

<p>
  <a href="https://github.com/h1tz1yang/Chronexus/actions/workflows/ci.yml"><img src="https://github.com/h1tz1yang/Chronexus/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-3.12-3776AB" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Data-Synthetic%20Only-0F766E" alt="Synthetic Data Only">
</p>

[English](README.md)

本地研究演示原型，支持连续病程浏览、随访流程模拟、队列统计、双知识图谱与知识证据检索。程序在内存中生成 **1,000 个带合成标识的样本**，不包含也不依赖任何真实病例库。

> **重要声明**：本项目**不是临床诊断产品**。请勿录入任何个人隐私或真实病历信息，也不得将输出用于诊疗决策。

![合成数据工作台](docs/screenshots/workbench.png)
![知识图谱](docs/screenshots/knowledge-graph.png)

## 本机启动

使用 Python 3.12，在仓库根目录执行：

```sh
python server.py
```

随后打开 <http://127.0.0.1:8100/login>。公开演示账号已预填，仅限本机体验，请勿对外部署或将其视为安全边界。

- **后端与界面**：由 Python 标准库提供网页与本地 API。
- **核心模块**：`chronic_data.py` 生成合成样本，`tcm_knowledge.py` 提供图谱规则，`local_store.py` 在进程内存中保存临时编辑（重启后清空，浏览器可能保留最近选择）。
- **可选依赖**：部分绘图导出功能需要 Matplotlib 与 NumPy；内置的 D3 7.9.0 随附[独立许可](_vendor/LICENSE)。

## 配置与隐私

请通过进程环境变量直接配置（`.env.example` 仅作模板，不会自动加载）：

- `CHRONEXUS_PORT`：监听端口，默认 `8100`（仅监听本机回环地址）。
- **外部问答默认关闭**：仅当同时设置 `CHRONEXUS_ALLOW_KNOWLEDGE_LLM=1` 与 `DEEPSEEK_API_KEY` 时，程序才会将命中的问题及对应知识条目发送至 DeepSeek。请仅使用合成问题；病例摘要始终留在本机。

## 验证

在安装 Node.js 22 的环境中运行：

```sh
python -m compileall -q .
python check_frontend.py
python test_regression.py
```

**16 项回归测试**使用随机本机端口和内存状态，且禁用外部问答。测试仅验证软件行为；临床有效性以及原创医学条目、问卷字典的再分发授权需另行核实。
