"""A1研究原料只读入口；复用现有基金缓存ORM，不触发联网或批准交易。"""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path




def read_protected_bytes(repository_root: Path, relative_path: str, sha256: str, allowed_directory: str) -> bytes:
    """共用本地证据保护：边界和指纹均核实后才返回内容。"""
    root=repository_root.resolve()
    directory=(root/allowed_directory).resolve()
    file=(root/relative_path).resolve()
    if not directory.is_relative_to(root) or not file.is_relative_to(directory):
        raise ValueError('EVIDENCE_PATH_DENIED')
    content=file.read_bytes()
    if hashlib.sha256(content).hexdigest()!=sha256:
        raise ValueError('EVIDENCE_FINGERPRINT_MISMATCH')
    return content

def read_protected_json(repository_root: Path, relative_path: str, sha256: str, allowed_directory: str) -> dict | list:
    content=read_protected_bytes(repository_root,relative_path,sha256,allowed_directory)
    if relative_path.endswith('.gz'):
        content=gzip.decompress(content)
    return json.loads(content)
