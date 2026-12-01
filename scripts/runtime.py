"""Resolve the installed Codex executable after desktop package upgrades."""
import os,shutil,time
from pathlib import Path

def remaining_timeout(m, maximum):
    deadline=getattr(m,'ANALYSIS_DEADLINE',None)
    if deadline is None:return maximum
    left=deadline-time.monotonic()
    if left<=0:raise TimeoutError('Daily analysis window ended; evidence remains pending')
    return min(maximum,left)

def resolve_codex(configured):
    candidates=[]
    found=shutil.which('codex.exe') or shutil.which('codex')
    if found:
        path=Path(found)
        if path.is_file() and path.suffix.lower()=='.exe':return str(path)
    old=Path(configured)
    if old.is_file() and old.suffix.lower()=='.exe':return str(old)
    # The package directory changes after each desktop update.
    apps=Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'WindowsApps'
    try:
        candidates.extend(sorted(apps.glob('OpenAI.Codex_*/app/resources/codex.exe'),key=lambda p:tuple(int(x) for x in p.parents[2].name.split('_')[1].split('.')),reverse=True))
    except (OSError,ValueError):pass
    candidates.append(old)
    for p in candidates:
        if p.is_file() and p.suffix.lower()=='.exe':return str(p)
    raise FileNotFoundError('Codex executable unavailable; desktop installation needs inspection')
