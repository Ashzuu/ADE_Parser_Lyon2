#!/bin/bash
export HOME="/home/evan"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export TZ="Europe/Paris"

cd /repos/persos/ADE_Parser_Lyon2 || exit 1
set -a
source .env
set +a

/repos/persos/ADE_Parser_Lyon2/.venv/bin/python main.py
