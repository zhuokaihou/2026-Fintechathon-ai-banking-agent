"""固定因子生成器。模拟周一至周五日历，不冒充真实中国节假日。"""
import hashlib
import json

DATASET_ID = "synthetic-v12"


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",",":")).encode()).hexdigest()


