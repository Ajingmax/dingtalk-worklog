from pathlib import Path
import zipfile
root=Path(__file__).resolve().parents[1]
out=root.parent/'isg.zip'
with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
 for p in root.rglob('*'):
  if p.is_file() and '__pycache__' not in p.parts and '.git' not in p.parts and p.suffix not in ('.pyc','.zip'):
   z.write(p,Path('isg')/p.relative_to(root))
print(out)
