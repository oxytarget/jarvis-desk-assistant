"""Запуск Джарвіса без вікна консолі (подвійний клік → іконка в треї). Журнал — у jarvis.log поруч."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)
log = open(os.path.join(HERE, "jarvis.log"), "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log
sys.argv = [os.path.join(HERE, "server.py"), "--keep"] + sys.argv[1:]

import server  # noqa: E402

server.main()
