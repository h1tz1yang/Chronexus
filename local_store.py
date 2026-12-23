"""Ephemeral synthetic demo state. Nothing is saved to disk."""
from copy import deepcopy
from threading import RLock

_state = {}
_lock = RLock()


def put(kind, key, value):
    with _lock:
        _state.setdefault(kind, {})[str(key)] = deepcopy(value)


def all_items(kind):
    with _lock:
        return deepcopy(_state.get(kind, {}))


def quality(patients):
    """Patient/latest-field completeness, not clinical validity or imputation."""
    fields = [('patient_id', '患者编号'), ('sbp', '收缩压'), ('hba1c', 'HbA1c'), ('egfr', 'eGFR')]
    cols = []
    for key, label in fields:
        vals = [p.get(key) if key == 'patient_id' else p.get('latest', {}).get(key) for p in patients]
        missing = sum(v is None or v == '' for v in vals)
        dup = len([v for v in vals if v not in (None, '')]) - len(set(v for v in vals if v not in (None, ''))) if key == 'patient_id' else None
        cols.append(dict(name=label, missing=missing, dup=dup, type='文本' if key == 'patient_id' else '数值'))
    return dict(columns=cols, anomalies=[], sample_size=len(patients),
                summary=f'实时扫描 {len(patients)} 位合成患者的最新字段；缺失按空值计数，仅患者编号检查重复。未实施插补或临床异常判定。',
                source='当前主数据源（合成演示）', mode='computed')
