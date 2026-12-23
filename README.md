# Chronexus 医脉经纬

<p>
  <a href="https://github.com/h1tz1yang/Chronexus/actions/workflows/ci.yml"><img src="https://github.com/h1tz1yang/Chronexus/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-3.12-3776AB" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Data-Synthetic%20Only-0F766E" alt="Synthetic Data Only">
</p>

[简体中文](README.zh-CN.md)

A local research prototype for exploring longitudinal records, simulated follow-up workflows, cohort summaries, knowledge graphs, and evidence lookup. It generates **1,000 labeled synthetic samples** in memory—no clinical database is included or required.

> **Disclaimer**: This is **not a clinical diagnosis product**. Do not enter personal information or real medical records, and never use outputs for diagnosis or treatment.

![Synthetic workbench](docs/screenshots/workbench.png)
![Knowledge graph](docs/screenshots/knowledge-graph.png)

## Start Locally

With Python 3.12, run from the repository root:

```sh
python server.py
```

Then open <http://127.0.0.1:8100/login>. The public demo login is prefilled for loopback exploration only—do not expose this service publicly or treat the login as a security boundary.

- **Server & UI**: Served using the Python standard library.
- **Core modules**: `chronic_data.py` generates synthetic samples, `tcm_knowledge.py` defines graph rules, and `local_store.py` keeps temporary edits in memory (cleared on restart; the browser may retain recent selections).
- **Optional dependencies**: Plot exports may require Matplotlib and NumPy. Bundled D3 7.9.0 retains its [own license](_vendor/LICENSE).

## Privacy and Configuration

Set process environment variables directly (`.env.example` is a template and is not loaded automatically):

- `CHRONEXUS_PORT`: Loopback port, defaults to `8100`.
- **External Q&A is off by default**: Only setting both `CHRONEXUS_ALLOW_KNOWLEDGE_LLM=1` and `DEEPSEEK_API_KEY` sends matched questions and supporting knowledge entries to DeepSeek. Use synthetic prompts only; record summaries remain local.

## Verify

With Node.js 22 installed:

```sh
python -m compileall -q .
python check_frontend.py
python test_regression.py
```

The **16 regression tests** run on a temporary loopback port with in-memory state and external Q&A disabled. They verify software behavior only; clinical validity and redistribution rights for original medical entries and questionnaires require separate review.
