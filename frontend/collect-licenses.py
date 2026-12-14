"""Collect licenses from installed production dependencies matching the lockfile without executing their code."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / 'frontend'
lock = json.loads((FRONTEND / 'package-lock.json').read_text())
sections = ['Frontend production dependency licenses\nGenerated from frontend/package-lock.json and installed packages.\n']
for relative, record in sorted(lock['packages'].items()):
    if not relative or record.get('dev'):
        continue
    directory = (FRONTEND / relative).resolve()
    if not directory.is_relative_to((FRONTEND / 'node_modules').resolve()):
        raise ValueError('Dependency directory escapes the allowed root:' + relative)
    metadata = json.loads((directory / 'package.json').read_text())
    name, version = metadata['name'], metadata['version']
    assert version == record['version'], (name, version, record['version'])
    assert metadata.get('license') in {'MIT', 'Apache-2.0', 'ISC', '0BSD'}, name
    sources = sorted(p for p in directory.iterdir() if p.is_file() and p.name.lower().startswith(('license', 'licence', 'copying')))
    sections.append('\n' + '=' * 72 + '\n' + name + ' ' + version + '\n')
    if sources:
        for source in sources:
            if not source.resolve().is_relative_to(directory):
                raise ValueError('License symlink escapes the package directory:' + name)
            sections.append(source.name + '\n\n' + source.read_text() + '\n')
    elif (name, version) == ('react-remove-scroll-bar', '2.3.8'):
        # This published version has no LICENSE file and its pinned upstream commit is inaccessible; do not claim to have recovered the original.
        assert metadata['license'] == 'MIT'
        author = metadata['author']
        sections.append('License: MIT (declared in the published package.json and README).\n'
                        'Upstream author declaration: ' + author + '\n'
                        'The published package has no LICENSE file; no copyright year is stated.\n'
                        'The following is the standard MIT permission and disclaimer text,\n'
                        'not a recovered upstream license file.\n\n'
                        + 'Permission is hereby' + (ROOT / 'LICENSE').read_text().split('Permission is hereby', 1)[1])
    else:
        raise ValueError('Full license text is missing; manual verification required:' + name)
output = ROOT / 'licenses/frontend-dependencies.txt'
output.write_text(''.join(sections))
print(str(output.relative_to(ROOT)))
