"""Пуска цялата Сора (без екран, тихо, без микрофон) и мери процесор и памет на празен ход."""
import os, subprocess, sys, time
import psutil
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PIXIE_SILENT="1", PIXIE_DATA=os.path.join(ROOT, "data", "test", "smoke"))
p = subprocess.Popen([os.path.join(ROOT, ".venv", "Scripts", "python.exe"), "-m", "pixie", "--no-mic", "--quiet",
                      "--say", "колко е часът", "--exit-after", "45"], cwd=ROOT, env=env)
root = psutil.Process(p.pid)
time.sleep(12)
procs = [root] + root.children(recursive=True)
print("процеси:", [(x.pid, x.name()) for x in procs])
cpu, rss = [], []
for x in procs:
    x.cpu_percent(None)
for _ in range(25):
    time.sleep(1)
    try:
        cpu.append(sum(x.cpu_percent(None) for x in procs) / psutil.cpu_count())
        rss.append(sum(x.memory_info().rss for x in procs) / 2**20)
    except psutil.NoSuchProcess:
        break
rc = p.wait(60)
print(f"exit={rc} idle CPU avg={sum(cpu)/len(cpu):.2f}% max={max(cpu):.2f}% RAM={max(rss):.0f} MB")
log = open(os.path.join(ROOT, "data", "test", "smoke", "logs", "pixie.log"), encoding="utf-8").read()
print("\n".join(l for l in log.splitlines()[-12:]))
