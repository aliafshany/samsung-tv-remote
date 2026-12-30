#!/bin/zsh
cd "${0:A:h}" || exit 1
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv && .venv/bin/pip -q install -r requirements.txt || exit 1; fi
(sleep 1; open http://127.0.0.1:8765) &
exec .venv/bin/python server.py
