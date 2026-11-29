#!/usr/bin/env python
"""
Mede a busca do índice nos desenhos da bancada, a frio e a quente, e o recall
contra o que a busca ANTIGA aproveitava (metade dos termos).

    python medir.py --dsn ... --volume 5000000 --variantes largo:antiga largo:raros \
        enxuto:raros enxuto:rum enxuto_ano:raros --saida resultado.json \
        --limpar "sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'"

As consultas são as que a aplicação monta (`pncp_indice.grupos_da_consulta`)
para itens REAIS da cotação de materiais de construção, com a janela de 365
dias que a cotação usa.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ))

ITENS = [
    "CABO FLEXÍVEL PVC 750 V, 3 CONDUTORES DE 4,0 MM2",
    "CABO DE COBRE, FLEXÍVEL, CLASSE 4 OU 5, ISOLAÇÃO EM PVC/A, ANTICHAMA BWF-B, 1 CONDUTOR, 450/750 V, SEÇÃO NOMINAL 2,5 MM2",
    "BUCHA DE REDUÇÃO DE PVC, SOLDÁVEL, CURTA 60X50MM, PARA ÁGUA FRIA PREDIAL",
    "BUCHA DE NYLON SEM ABA S6",
    "AÇO CA-50, 10,0 MM, VERGALHÃO DE 12M",
    "AÇO CA-60, 4,2 MM OU 5,0 MM, DOBRADO E CORTADO",
    "ARGAMASSA COLANTE AC 2, SACO DE 20KG",
    "CIMENTO PORTLAND COMPOSTO CPIIE32 - SACO C/50KG",
    "LÂMPADA LED 40W BIVOLT BRANCA, FORMATO TRADICIONAL (BASE E27)",
    "TINTA LÁTEX ACRÍLICA, COR BRANCA (BALDE COM 18L)",
    "JOELHO PVC, SOLDÁVEL, 90 GRAUS, 25 MM, COR MARROM, PARA ÁGUA FRIA PREDIAL",
    "DISJUNTOR TERMOMAGNÉTICO PARA TRILHO DIN (IEC), MONOPOLAR, 6 ATÉ 32A",
    "CAIXA D'AGUA EM POLIETILENO 1000 LITROS, COM TAMPA",
    "TUBO PVC, SOLDÁVEL, DE 25MM, ÁGUA FRIA (NBR-5648) - 6 M",
    "INTERRUPTOR SIMPLES 10A, 250V, CONJUNTO MONTADO PARA EMBUTIR 4\" X 2\"",
    "PREGO DE AÇO POLIDO COM CABEÇA 18X27",
    "LUVA DE PROTEÇÃO, MODELO VAQUETA; CONFECCIONADA EM COURO (PAR)",
    "TELHA DE FIBROCIMENTO ONDULADA E = 4 MM, DE 2,44 X 0,50 M",
    "AREIA GROSSA",
    "SEIXO LAVADO",
    "FITA ISOLANTE ADESIVA ANTICHAMA, USO ATE 750V, EM ROLO DE 19MM X20M",
    "FITA CREPE ROLO DE 25 MM X 50 M",
    "PORTA DE COMPENSADO NAVAL, RESISTENTE A UMIDADE, TAMANHO 70X210CM",
    "MASSA CORRIDA PARA SUPERFÍCIES DE AMBIENTES INTERNOS - BALDE 18 L",
    "MARTELO UNHA 27MM COM CABO DE MADEIRA",
    "VASSOURA TIPO GARI, DE PIAÇAVA 40 CM COM CABO",
    "CAPACETE DE SEGURANÇA CLASSE B, COM CASCO DE ABA FRONTAL",
    "ÓCULOS DE SEGURANÇA CONTRA IMPACTOS COM LENTE INCOLOR",
    "BOTA DE PVC PRETA, CANO MÉDIO, SEM FORRO, PAR",
    "ELETRODUTO PVC FLEXÍVEL CORRUGADO, COR AMARELA, DE 25MM",
    "LUVA DE CORRER PVC, JE, DN 100MM, PARA REDE COLETORA DE ESGOTO",
    "CAP PVC, SOLDÁVEL, 25MM, PARA ÁGUA FRIA PREDIAL",
    "TOMADA 2P+T 10A, 250V (APENAS MODULO)",
    "QUADRO DE DISTRIBUIÇÃO, EM PVC, DE EMBUTIR, PARA 12 DISJUNTORES NEMA",
    "COLA BRANCA BASE PVA",
    "LIXA EM FOLHA PARA FERRO, NUMERO 150",
    "SERROTE 26 POL",
    "TRENA 5 M EM ACO",
    "CADEADO SIMPLES, CORPO EM LATÃO MACIÇO, COM LARGURA DE 25 MM",
    "PISO EM CERÂMICA ESMALTADA EXTRA, PEI MAIOR OU IGUAL A 4",
]


def _termos():
    from src.precos.fontes import Consulta
    from src.precos.pncp_indice import grupos_da_consulta

    saida = []
    for item in ITENS:
        grupos = grupos_da_consulta(Consulta(descricao=item))
        if grupos:
            saida.append((item, grupos[0]))
    return saida


def _p(valores, q):
    if not valores:
        return None
    ordenados = sorted(valores)
    return round(ordenados[min(len(ordenados) - 1, int(q * len(ordenados)))], 1)


def _resumo(valores: list[float], prefixo: str) -> dict:
    """média, P50, P95, P99 e máximo (com 40 consultas o P99 é o 40º valor)."""
    return {f"{prefixo}_media_ms": round(statistics.mean(valores), 1) if valores else None,
            f"{prefixo}_p50_ms": _p(valores, 0.5), f"{prefixo}_p95_ms": _p(valores, 0.95),
            f"{prefixo}_p99_ms": _p(valores, 0.99), f"{prefixo}_max_ms": _p(valores, 1.0)}


def _cgroup(conteiner: str) -> dict:
    """CPU (µs acumulados) e memória do contêiner do PostgreSQL, pelo cgroup v2."""
    if not conteiner:
        return {}
    try:
        saida = subprocess.run(
            ["docker", "exec", conteiner, "sh", "-c",
             "cat /sys/fs/cgroup/cpu.stat; echo mem $(cat /sys/fs/cgroup/memory.current);"
             " echo pico $(cat /sys/fs/cgroup/memory.peak 2>/dev/null || echo 0)"],
            capture_output=True, text=True, timeout=20, check=True).stdout
    except Exception:  # noqa: BLE001 — recurso é informação, não requisito
        return {}
    campos = dict(linha.split()[:2] for linha in saida.splitlines() if len(linha.split()) >= 2)
    return {"cpu_us": int(campos.get("usage_usec", 0)), "mem_bytes": int(campos.get("mem", 0)),
            "pico_bytes": int(campos.get("pico", 0))}


def _blocos(c) -> dict:
    linha = c.execute("select blks_read, blks_hit, temp_bytes from pg_stat_database "
                      "where datname = current_database()").fetchone()
    return {"lidos_disco": int(linha[0]), "cache": int(linha[1]), "temp_bytes": int(linha[2])}


def _delta(antes: dict, depois: dict) -> dict:
    return {k: depois[k] - antes[k] for k in antes if k in depois and k not in ("mem_bytes", "pico_bytes")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=os.environ.get("BENCH_DSN", ""))
    ap.add_argument("--volume", type=int, required=True)
    ap.add_argument("--variantes", nargs="+", required=True)
    ap.add_argument("--referencia", default="enxuto:antiga",
                    help="tabela:modo cuja lista filtrada por metade dos termos é o recall de base")
    ap.add_argument("--desde", default=(date(2026, 11, 28) - timedelta(days=365)).isoformat())
    ap.add_argument("--limpar", default="", help="comando que esvazia o cache do SO")
    ap.add_argument("--reiniciar", default="", help="comando que reinicia o PostgreSQL (zera o shared_buffers)")
    ap.add_argument("--saida", required=True)
    ap.add_argument("--conteiner", default=os.environ.get("BENCH_CONTEINER", ""),
                    help="contêiner do PostgreSQL, para CPU e memória pelo cgroup")
    ap.add_argument("--limite-s", type=float, default=float(os.environ.get("BENCH_LIMITE_S", 1500)),
                    help="teto de tempo por variante; estourou, a variante fica marcada como interrompida")
    args = ap.parse_args()
    import psycopg

    consultas = _termos()
    resultado = {"volume": args.volume, "desde": args.desde, "consultas": len(consultas),
                 "variantes": {}}

    def conectar():
        for _ in range(60):
            try:
                c = psycopg.connect(args.dsn, autocommit=True)
                c.execute("set statement_timeout = '60s'")
                return c
            except psycopg.OperationalError:
                time.sleep(1)
        raise SystemExit("PostgreSQL não voltou")

    def esvaziar():
        if args.reiniciar:
            subprocess.run(args.reiniciar, shell=True, check=True)
        if args.limpar:
            subprocess.run(args.limpar, shell=True, check=True)

    conjuntos: dict[str, list[set]] = {}
    for variante in [args.referencia, *[v for v in args.variantes if v != args.referencia]]:
        tabela, modo = variante.split(":")
        esvaziar()
        c = conectar()
        # `modo+largo`: depois da busca na enxuta, busca as 50 linhas inteiras
        # na larga pela chave — o custo real do desenho com tabela de busca
        modo, _, buscar_linha = modo.partition("+")
        medida = {"frio_ms": [], "quente_ms": [], "timeouts": 0, "linhas": []}
        recursos = {}
        listas = []
        inicio_variante = time.monotonic()
        interrompida = False
        for rodada in ("frio_ms", "quente_ms"):
            antes = {**_blocos(c), **_cgroup(args.conteiner)}
            for n, (_item, termos) in enumerate(consultas, 1):
                if time.monotonic() - inicio_variante > args.limite_s:
                    interrompida = True
                    break
                t0 = time.perf_counter()
                try:
                    linhas = c.execute(
                        "select id_externo from bench_buscar(%s, %s::text[], %s::date, 50, %s)",
                        (tabela, termos, args.desde, modo)).fetchall()
                    if buscar_linha and linhas:
                        c.execute(f"select length(bruto) from {buscar_linha} where id_externo = any(%s)",
                                  ([l[0] for l in linhas],)).fetchall()
                except psycopg.errors.QueryCanceled:
                    medida["timeouts"] += 1
                    linhas = []
                medida[rodada].append((time.perf_counter() - t0) * 1000)
                if rodada == "frio_ms":
                    listas.append({l[0] for l in linhas})
                    medida["linhas"].append(len(linhas))
                if n % 10 == 0:
                    print(f"    [{time.strftime('%H:%M:%S')}] {variante} {rodada} {n}/{len(consultas)}"
                          f" média {statistics.mean(medida[rodada]):.0f} ms", flush=True)
            depois = {**_blocos(c), **_cgroup(args.conteiner)}
            recursos[rodada.replace("_ms", "")] = {
                **_delta(antes, depois),
                "mem_mb": round(depois.get("mem_bytes", 0) / 2**20),
                "pico_mb": round(depois.get("pico_bytes", 0) / 2**20)}
            if interrompida:
                break
        while len(listas) < len(consultas):
            listas.append(set())
        if variante == args.referencia:
            # o que a aplicação aproveitava: metade dos termos, contado no banco
            aproveitaveis = []
            for (_item, termos), ids in zip(consultas, listas):
                if not ids:
                    aproveitaveis.append(set())
                    continue
                ok = c.execute(
                    "select r.id_externo from " + tabela + " r where r.id_externo = any(%s) and "
                    "(select count(*) from unnest(%s::text[]) w(x) where "
                    "numnode(plainto_tsquery('portuguese', w.x)) > 0 and "
                    "r.busca @@ plainto_tsquery('portuguese', w.x)) * 2 >= "
                    "(select count(*) from unnest(%s::text[]) w(x) where "
                    "numnode(plainto_tsquery('portuguese', w.x)) > 0)",
                    (list(ids), termos, termos)).fetchall()
                aproveitaveis.append({l[0] for l in ok})
            conjuntos["aproveitaveis"] = aproveitaveis
        c.close()
        base = conjuntos["aproveitaveis"]
        perdidas = sum(len(a - b) for a, b in zip(base, listas))
        total = sum(len(a) for a in base)
        resultado["variantes"][variante] = {
            **_resumo(medida["frio_ms"], "frio"), **_resumo(medida["quente_ms"], "quente"),
            "consultas_medidas": [len(medida["frio_ms"]), len(medida["quente_ms"])],
            "interrompida_por_limite": interrompida,
            "recursos": recursos,
            "timeouts_60s": medida["timeouts"],
            "aproveitaveis_da_antiga": total, "perdidas": perdidas,
            "recall": round(1 - perdidas / total, 4) if total else None,
            "linhas_medias": round(statistics.mean(medida["linhas"]), 1) if medida["linhas"] else 0,
        }
        print(variante, json.dumps(resultado["variantes"][variante]), flush=True)
    Path(args.saida).write_text(json.dumps(resultado, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
