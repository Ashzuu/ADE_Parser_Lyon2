#!/bin/bash
cd /repos/persos/ADE_Parser_Lyon2 || exit 1
set -a
source .env
set +a

/repos/persos/ADE_Parser_Lyon2/.venv/bin/python main.py