"""Troca de dataset rotulado entre usuarios, sem expor ninguem.

Este modulo existe por causa de uma limitacao dura: uma pessoa sozinha demora
MUITO para juntar rotulo suficiente. Cheater e classe rara; para chegar aos 15
banidos que o treino exige, sao centenas de partidas e meses de espera pelos
bans. Duas ou tres pessoas trocando features chegam la muito antes.

O que sai daqui NAO identifica jogador:

- o SteamID vira um hash com sal escolhido por quem exporta. Sem o sal, nao da
  para voltar ao SteamID nem por forca bruta (o espaco de SteamID e pequeno o
  bastante para ser varrido - sem sal, hash nao protegeria nada).
- nome, mapa e nome de arquivo ficam de fora.
- sobram os valores dos sinais e o rotulo, que e o que serve para treinar.

O efeito colateral proposital: dois exports com sais diferentes nao se
cruzam. Se voce quer que o MESMO jogador seja reconhecido entre os seus
proprios exports, use o mesmo sal - e entenda que quem tiver o sal consegue
testar se um SteamID especifico esta no arquivo.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import time
from pathlib import Path

from .ml import FEATURES
from .private_files import write_private

FORMAT_VERSION = 1
MAX_DATASET_BYTES = 64 * 1024 * 1024
MAX_DATASET_RECORDS = 500_000
MAX_DATASET_FILES = 64
MAX_DATASET_BATCH_BYTES = 128 * 1024 * 1024


def _reject_json_constant(value: str):
    raise ValueError(f"constante JSON nao permitida: {value}")


def _bounded_paths(paths) -> list:
    selected = list(paths)
    if len(selected) > MAX_DATASET_FILES:
        raise ValueError("o lote pode conter no maximo 64 arquivos")
    total_bytes = 0
    for path in selected:
        try:
            total_bytes += Path(path).stat().st_size
        except OSError as exc:
            raise ValueError(f"nao consegui ler {Path(path).name}") from exc
        if total_bytes > MAX_DATASET_BATCH_BYTES:
            raise ValueError("o lote de datasets excede 128 MiB")
    return selected


def new_salt() -> str:
    return secrets.token_hex(16)


def pseudonymize(steamid: int, salt: str) -> str:
    """Hash com sal, truncado. HMAC para o sal nao ser so um prefixo."""
    digest = hmac.new(salt.encode("utf-8"), str(int(steamid)).encode("utf-8"),
                      hashlib.sha256).hexdigest()
    return digest[:20]


def export_dataset(store, path, salt: str = "", note: str = "") -> dict:
    """Grava um arquivo de troca com features + rotulo, sem identificacao."""
    salt = salt or new_salt()
    rows = store.labeled_dataset()
    if not rows:
        raise ValueError("banco vazio: nada para exportar")

    records = []
    for row in rows:
        signals = row.get("signals") or {}
        features = {}
        for name in FEATURES:
            entry = signals.get(name)
            if isinstance(entry, dict) and entry.get("value") is not None:
                features[name] = round(float(entry["value"]), 4)
        if not features:
            continue
        records.append({
            "p": pseudonymize(row["steamid"], salt),
            "f": features,
            "y": int(row.get("label", 0)),
            "s": round(float(row.get("score") or 0.0), 1),
        })

    payload = {
        "formato": FORMAT_VERSION,
        "gerado_em": int(time.time()),
        "nota": note,
        "features": list(FEATURES),
        "observacoes": len(records),
        "jogadores": len({r["p"] for r in records}),
        "positivos": len({r["p"] for r in records if r["y"]}),
        "registros": records,
    }
    out = write_private(path, json.dumps(payload, ensure_ascii=False))
    return {
        "arquivo": str(out),
        "sal": salt,
        "observacoes": payload["observacoes"],
        "jogadores": payload["jogadores"],
        "positivos": payload["positivos"],
        "aviso": ("guarde o sal se quiser que exports futuros seus cruzem com "
                  "este; nao publique o sal junto do arquivo"),
    }


def read_dataset(path) -> dict:
    source = Path(path)
    if not source.is_file() or source.stat().st_size > MAX_DATASET_BYTES:
        raise ValueError("dataset ausente ou maior que 64 MiB")
    with source.open("rb") as stream:
        encoded = stream.read(MAX_DATASET_BYTES + 1)
    if len(encoded) > MAX_DATASET_BYTES:
        raise ValueError("dataset maior que 64 MiB")
    raw = json.loads(encoded.decode("utf-8"), parse_constant=_reject_json_constant)
    if not isinstance(raw, dict):
        raise ValueError(f"{Path(path).name} nao e um dataset do csradar")
    version = raw.get("formato")
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(
            f"formato de dataset invalido ou nao suportado: {version!r}")

    declared = raw.get("features")
    records = raw.get("registros")
    if (not isinstance(declared, list)
            or any(not isinstance(name, str) or name not in FEATURES for name in declared)
            or len(set(declared)) != len(declared)):
        raise ValueError("lista de features invalida")
    if not isinstance(records, list) or len(records) > MAX_DATASET_RECORDS:
        raise ValueError("lista de registros ausente ou acima de 500.000 itens")
    note = raw.get("nota", "")
    if not isinstance(note, str) or len(note) > 500:
        raise ValueError("nota do dataset deve ter ate 500 caracteres")

    pseudonyms, positives = set(), set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"registro {index} invalido")
        pseudonym = record.get("p")
        if not isinstance(pseudonym, str) or not re.fullmatch(r"[0-9a-f]{20}", pseudonym):
            raise ValueError(f"pseudonimo invalido no registro {index}")
        features = record.get("f")
        if (not isinstance(features, dict) or not features
                or any(name not in declared for name in features)):
            raise ValueError(f"features invalidas no registro {index}")
        for name, value in features.items():
            try:
                valid_value = (not isinstance(value, bool)
                               and isinstance(value, (int, float))
                               and math.isfinite(float(value))
                               and 0 <= value <= 1)
            except (OverflowError, ValueError):
                valid_value = False
            if not valid_value:
                raise ValueError(f"valor de feature invalido no registro {index}: {name}")
        label = record.get("y")
        score = record.get("s")
        if type(label) is not int or label not in (0, 1):
            raise ValueError(f"rotulo invalido no registro {index}")
        try:
            valid_score = (not isinstance(score, bool)
                           and isinstance(score, (int, float))
                           and math.isfinite(float(score))
                           and 0 <= score <= 100)
        except (OverflowError, ValueError):
            valid_score = False
        if not valid_score:
            raise ValueError(f"score invalido no registro {index}")
        pseudonyms.add(pseudonym)
        if label:
            positives.add(pseudonym)

    counts = (raw.get("observacoes"), raw.get("jogadores"), raw.get("positivos"))
    expected = (len(records), len(pseudonyms), len(positives))
    if any(type(value) is not int for value in counts) or counts != expected:
        raise ValueError("contagens do dataset nao correspondem aos registros")
    return raw


def merge_for_training(store, paths) -> list:
    """Junta o banco local com arquivos recebidos, em linhas de treino.

    Devolve o formato que `ml.train` consome, com identificadores que nao
    colidem entre fontes: cada arquivo ganha um prefixo proprio, porque dois
    exports com sais diferentes podem ter pseudonimos iguais por acaso.
    """
    from .ml import _value_of

    rows = []
    for entry in store.labeled_dataset():
        signals = entry.get("signals") or {}
        rows.append({
            "steamid": f"local:{entry['steamid']}",
            "name": "",
            "x": [_value_of(signals, f) for f in FEATURES],
            "y": int(entry.get("label", 0)),
        })

    imported_records = 0
    for index, path in enumerate(_bounded_paths(paths)):
        payload = read_dataset(path)
        imported_records += len(payload["registros"])
        if imported_records > MAX_DATASET_RECORDS:
            raise ValueError("o lote de treino excede 500.000 registros externos")
        tag = f"ext{index}"
        for record in payload.get("registros") or []:
            features = record.get("f") or {}
            rows.append({
                "steamid": f"{tag}:{record.get('p', '')}",
                "name": "",
                "x": [float(features.get(f, 0.0)) for f in FEATURES],
                "y": int(record.get("y", 0)),
            })
    return rows


def summary(paths) -> dict:
    """Resumo do que ha nos arquivos, antes de misturar com o seu banco."""
    total = positives = players = 0
    arquivos = []
    for path in _bounded_paths(paths):
        payload = read_dataset(path)
        total += int(payload.get("observacoes") or 0)
        positives += int(payload.get("positivos") or 0)
        players += int(payload.get("jogadores") or 0)
        arquivos.append({
            "arquivo": str(path),
            "observacoes": payload.get("observacoes"),
            "jogadores": payload.get("jogadores"),
            "positivos": payload.get("positivos"),
            "nota": payload.get("nota", ""),
        })
    return {"arquivos": arquivos, "observacoes": total,
            "jogadores": players, "positivos": positives}
