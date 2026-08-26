import re
import pathlib
from collections import defaultdict

src = pathlib.Path('src')
HOLE = '\x00'

defined = set()
for css in sorted((src / 'styles').glob('*.css')):
    text = re.sub(r'/\*.*?\*/', '', css.read_text(encoding='utf-8'), flags=re.S)
    defined |= set(re.findall(r'\.(-?[A-Za-z_][\w-]*)', text))


def class_tokens(expr, is_plain_string):
    """从一处 className 的值里取出类名。"""
    if is_plain_string:
        return expr.split(), set()

    # 先剥掉比较运算的操作数：`rightKind === 'draft' ? 'is-active' : ''`
    # 里的 'draft' 是被比较的值，不是类名。不剥会把它当成「用了但没样式」，
    # 从而对一个根本不存在的类名永久失效。
    expr = re.sub(r'[=!]==?\s*(\'[^\']*\'|"[^"]*")', ' ', expr)

    tokens, dynamic = [], set()
    for tpl in re.findall(r'`([^`]*)`', expr):
        for t in re.sub(r'\$\{[^}]*\}', ' ' + HOLE + ' ', tpl).split():
            tokens.append(t)
    for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", expr):
        tokens += (a or b).split()

    keep = []
    for t in tokens:
        if t == HOLE:
            continue
        if t.endswith('-') or HOLE in t:
            dynamic.add(t.replace(HOLE, ''))
            continue
        if re.fullmatch(r'[A-Za-z][\w-]*', t):
            keep.append(t)
    return keep, dynamic


used = {}
all_dynamic = set()
for tsx in sorted(src.rglob('*.tsx')):
    if '.test.' in tsx.name:
        continue
    rel = str(tsx.relative_to(src)).replace('\\', '/')
    text = tsx.read_text(encoding='utf-8')
    for m in re.finditer(r'className=(?:"([^"]*)"|\{((?:[^{}`]|`[^`]*`)*)\})', text):
        plain = m.group(1) is not None
        toks, dyn = class_tokens(m.group(1) if plain else m.group(2), plain)
        all_dynamic |= dyn
        for t in toks:
            used.setdefault(t, set()).add(rel)

missing = sorted(c for c in used if c not in defined)

groups = defaultdict(list)
for cls in missing:
    files = sorted(used[cls])
    groups[files[0] if len(files) == 1 else '（多处共用）'].append(cls)

lines = []
for key in sorted(groups, key=lambda k: (k == '（多处共用）', k)):
    lines.append('')
    lines.append('  // ' + key)
    row = []
    for cls in groups[key]:
        row.append("'" + cls + "',")
        if len(' '.join(row)) > 74:
            lines.append('  ' + ' '.join(row))
            row = []
    if row:
        lines.append('  ' + ' '.join(row))

pathlib.Path('wl.txt').write_text('\n'.join(lines).lstrip('\n'), encoding='utf-8')
print('defined', len(defined), 'used', len(used), 'missing', len(missing))
print('dynamic prefixes:', sorted(all_dynamic))
for name in ('content', 'draft', 'assistant', 'error', 'idle', 'chat', 'ok', 'failed', 'manual', 'volumes'):
    print(f'  {name:10} still-missing={name in missing}  used={name in used}')
