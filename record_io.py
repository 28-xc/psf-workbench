"""Read and write experiment records as block-style YAML."""
from __future__ import annotations

from pathlib import Path
import sys

try:
    import yaml
except ImportError:
    for parent in Path(__file__).resolve().parents:
        packages = parent / '.tools/python-packages'
        if packages.is_dir():
            sys.path.insert(0, str(packages))
            break
    try:
        import yaml
    except ImportError as error:
        raise ImportError('Install the data dependency: python -m pip install PyYAML==6.0.3') from error


class RecordDumper(getattr(yaml, 'CSafeDumper', yaml.SafeDumper)):
    def ignore_aliases(self, data):
        return True


def _string(dumper, value):
    return dumper.represent_scalar('tag:yaml.org,2002:str', value,
                                   style='|' if '\n' in value else None)


RecordDumper.add_representer(str, _string)
RecordLoader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)


def _plain(value):
    """Retain the string object keys used by the original mathematical records."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError('Unsupported record value: ' + type(value).__name__)


def dumps_record(value):
    return yaml.dump(_plain(value), Dumper=RecordDumper, allow_unicode=True,
                     sort_keys=False, default_flow_style=False, width=110)


def loads_record(text):
    if isinstance(text, bytes):
        text = text.decode('utf-8-sig')
    return yaml.load(text.lstrip('\ufeff'), Loader=RecordLoader)


def load_record(path):
    path = Path(path)
    text = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower() not in ('.yaml', '.yml'):
        raise ValueError('Expected a YAML record: ' + str(path))
    return loads_record(text)


def write_record(path, value):
    path = Path(path)
    if path.suffix.lower() not in ('.yaml', '.yml'):
        raise ValueError('New records must use .yaml or .yml: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps_record(value), encoding='utf-8')


def human_text(value):
    """Compact table-cell prose without serialized object syntax."""
    if value is None:
        return '—'
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, dict):
        return '; '.join(str(key) + ': ' + human_text(item) for key, item in value.items()) or '空'
    if isinstance(value, (list, tuple)):
        return '(' + ', '.join(human_text(item) for item in value) + ')' if value else '空'
    return str(value)

