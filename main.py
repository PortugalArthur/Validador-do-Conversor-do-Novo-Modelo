"""Execute este arquivo para abrir a aplicação unificada em Streamlit."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

RAIZ = Path(__file__).resolve().parent


def preparar_execucao():
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx(suppress_warning=True) is not None:
            return
    except ImportError:
        pass
    python_venv = RAIZ / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    uv = shutil.which("uv")
    if not python_venv.is_file():
        print("Preparando o ambiente do validador unificado...")
        if uv:
            subprocess.check_call([uv, "venv", "--python", sys.executable, str(RAIZ / ".venv")])
        else:
            subprocess.check_call([sys.executable, "-m", "venv", str(RAIZ / ".venv")])
    verificar = "import streamlit,pandas,numpy,pyarrow,inewave,openpyxl"
    if subprocess.run([str(python_venv), "-c", verificar], capture_output=True).returncode:
        print("Instalando as dependências somente no ambiente virtual do projeto...")
        if uv:
            subprocess.check_call([uv, "pip", "install", "--python", str(python_venv), "-r", str(RAIZ / "requirements.txt")])
        else:
            subprocess.check_call([str(python_venv), "-m", "pip", "install", "-r", str(RAIZ / "requirements.txt")])
    ambiente = os.environ.copy()
    ambiente["PYTHONUTF8"] = "1"
    ambiente["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    comando = [str(python_venv), "-m", "streamlit", "run", str(RAIZ / "main.py"),
               "--server.headless=false", "--server.showEmailPrompt=false"]
    try:
        raise SystemExit(subprocess.call(comando, cwd=str(RAIZ), env=ambiente))
    except KeyboardInterrupt:
        raise SystemExit(0)


if __name__ == "__main__":
    preparar_execucao()
    from app_unificada.aplicacao import renderizar
    renderizar()
