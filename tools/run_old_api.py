"""Run the current (MongoDB) backend once per app, on ports 9001-9007, for comparison."""
import os
import signal
import sys

APPS = ["jee-mains", "neet", "jee-advanced", "mht-cet-pcm", "mht-cet-pcb", "mpsc-gs", "police-bharti"]

CHILD = """
import os, sys
sys.path.insert(0, "/srv/old")
os.chdir("/tmp"); os.makedirs("resources-data", exist_ok=True)
from motor.motor_asyncio import AsyncIOMotorCollection
original = AsyncIOMotorCollection.create_index
async def tolerant(self, *a, **k):
    try:
        return await original(self, *a, **k)
    except Exception as e:  # the dev copy holds a few rows the unique indexes reject
        print("index skipped:", self.name, str(e)[:80])
AsyncIOMotorCollection.create_index = tolerant
from app.utils.rate_limiter import limiter
limiter.enabled = False
import uvicorn
from app.main import app
uvicorn.run(app, host="0.0.0.0", port=int(os.environ["PORT"]), log_level="warning")
"""

children = []
for port, app_id in enumerate(APPS, start=9001):
    pid = os.fork()
    if pid == 0:
        env = dict(os.environ, PORT=str(port), DATABASE_NAME=app_id, MONGODB_URL=os.environ["OLD_MONGODB_URL"])
        os.execvpe(sys.executable, [sys.executable, "-c", CHILD], env)
    children.append(pid)

signal.signal(signal.SIGTERM, lambda *_: [os.kill(p, signal.SIGTERM) for p in children])
for pid in children:
    os.waitpid(pid, 0)
