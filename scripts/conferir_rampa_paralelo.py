#!/usr/bin/env python
"""Confere a rampa de paralelo da cotação (28/11/2026): lê as medições com
fontes reais (`medir_cotacao_lote.py --paralelo N`) e reprova se houver 429,
se o padrão da configuração não for o menor N do patamar de tempo, ou se a
medição de algum N estiver faltando."""
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "apps" / "api"))
from govconect_api.config import COLETA_PARALELO_PADRAO  # noqa: E402

PASTA = RAIZ / "docs" / "pesquisa-precos-2026-11" / "medicao"
medidas = {}
for n in (1, 2, 4, 6):
    d = json.loads((PASTA / f"paralelo-p{n}.json").read_text(encoding="utf-8"))
    assert d["paralelo"] == n and d["processados"] == d["itens"], n
    medidas[n] = d
    print(f"p={n}: {d['duracao_s']} s, 429={d['http_429']}, falhas={d['falhas_de_fonte']}, "
          f"prontos={d['prontos']}/{d['itens']}")
assert all(m["http_429"] == 0 for m in medidas.values()), "houve 429"
melhor = min(m["duracao_s"] for m in medidas.values())
patamar = min(n for n, m in medidas.items() if m["duracao_s"] <= melhor * 1.05)
print(f"menor paralelo no patamar: {patamar}; padrão configurado: {COLETA_PARALELO_PADRAO}")
assert COLETA_PARALELO_PADRAO == patamar
