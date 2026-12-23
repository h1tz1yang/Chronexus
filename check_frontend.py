"""Syntax check both rendered pages and local JS assets with Node."""
import re
import subprocess
from pathlib import Path

import server

for page in (server.LOGIN_HTML, server.HTML):
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    assert scripts, "No inline scripts found"
    for script in scripts:
        subprocess.run(["node", "--check"], input=script.encode(), check=True)
for path in ("_assets/workbench.js", "_vendor/d3.min.js"):
    subprocess.run(["node", "--check", str(Path(__file__).parent / path)], check=True)
print("Login, dashboard, workbench and D3 syntax OK")
