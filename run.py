"""One-command setup: python run.py  (creates .venv, installs, builds a demo incident, opens the app)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required.")
os.chdir(ROOT)
if not PY.exists():
    subprocess.check_call([sys.executable, "-m", "venv", ".venv"])
subprocess.check_call([str(PY), "-m", "pip", "install", "-q", "-r", "requirements.txt"])

scenario = sys.argv[1] if len(sys.argv) > 1 else "d_02"
world = ROOT / "world" / scenario
config = world / "config.yaml"
if not config.exists():
    subprocess.check_call([str(PY), "-c",
                           f"import sim,pathlib; sim.generate_world('{scenario}', pathlib.Path(r'{world}'))"])
if os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("GEMINI_API_KEY"):
    config.write_text(config.read_text(encoding="utf-8").replace("provider: gemini", "provider: anthropic"), encoding="utf-8")
elif not os.environ.get("GEMINI_API_KEY") and os.environ.get("LLM_PROVIDER") != "ollama":
    print("WARNING: set GEMINI_API_KEY or ANTHROPIC_API_KEY, otherwise investigations will fail.")
env = dict(os.environ, RCA_CONFIG=str(config))
sys.exit(subprocess.call([str(PY), "-m", "streamlit", "run", "ui/app.py"], env=env))
