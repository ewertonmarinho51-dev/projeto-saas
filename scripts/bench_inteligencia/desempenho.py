#!/usr/bin/env python3
"""
Desempenho: o que foi MEDIDO aqui e, à parte, o que é PROJEÇÃO.

Compara dois lugares para o trigrama — sobre as linhas (índice GIN de
trigramas na descrição) e sobre o vocabulário (memória do processo) — com a
busca textual de referência, em 250 mil, 500 mil e 1 milhão de linhas.
As linhas acima do recorte são repetição dele com outro número no fim: servem
para custo de índice e de leitura, não para medir qualidade nem vocabulário.
O vocabulário é medido só em linhas reais.

    desempenho.py            mede e grava desempenho.json (~1 min)
"""
import json
import math
import random
import re
import statistics
import time

import psycopg
from comum import AQUI, DSN, corpus, itens, sem_acento

TAMANHOS = (250_000, 500_000, 1_000_000)
ALVOS = (10_000_000, 50_000_000, 100_000_000)


def p95(valores):
    return sorted(valores)[max(0, math.ceil(0.95 * len(valores)) - 1)]


def resumo(valores):
    return {"mediana_ms": round(statistics.median(valores) * 1000, 2),
            "p95_ms": round(p95(valores) * 1000, 2), "n": len(valores)}


def potencia(xs, ys):
    """y = k·x^b por mínimos quadrados no log."""
    lx, ly = [math.log(x) for x in xs], [math.log(y) for y in ys]
    mx, my = statistics.mean(lx), statistics.mean(ly)
    b = sum((a - mx) * (c - my) for a, c in zip(lx, ly)) / sum((a - mx) ** 2 for a in lx)
    return math.exp(my - b * mx), b


def banco(textos, consultas):
    saida = []
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("set statement_timeout='60s'; set maintenance_work_mem='1GB'; set jit=off")
        c.execute("drop table if exists bench_escala")
        c.execute("create unlogged table bench_escala(id bigserial, texto text, busca tsvector)")
        c.execute("create temp table base(texto text)")
        with c.cursor().copy("copy base from stdin") as copia:
            for t in textos:
                copia.write_row((t,))
        c.execute("alter table base add busca tsvector")
        c.execute("update base set busca=to_tsvector('portuguese',texto)")
        ha = 0
        for tamanho in TAMANHOS:
            c.execute("drop index if exists escala_tsv; drop index if exists escala_trgm")
            c.execute("insert into bench_escala(texto,busca) select texto||' '||g, busca from "
                      "generate_series(%s::int,%s::int) g, base limit %s",
                      (ha // len(textos) + 1, tamanho // len(textos) + 2, tamanho - ha))
            ha = tamanho
            t0 = time.perf_counter()
            c.execute("create index escala_tsv on bench_escala using gin(busca)")
            t1 = time.perf_counter()
            c.execute("create index escala_trgm on bench_escala using gin(texto gin_trgm_ops)")
            t2 = time.perf_counter()
            c.execute("analyze bench_escala")
            textual, trigrama, estouros = [], [], 0
            for q in consultas:
                t = time.perf_counter()
                c.execute("select id from bench_escala where busca @@ "
                          "plainto_tsquery('portuguese',%s) limit 200", (q,)).fetchall()
                textual.append(time.perf_counter() - t)
                t = time.perf_counter()
                try:
                    c.execute("set statement_timeout='3s'")
                    c.execute("select id from bench_escala where %s <%% texto "
                              "order by word_similarity(%s,texto) desc limit 200", (q, q)).fetchall()
                except psycopg.errors.QueryCanceled:
                    estouros += 1
                trigrama.append(time.perf_counter() - t)
                c.execute("set statement_timeout='60s'")
            tam = c.execute("select pg_relation_size('bench_escala'), "
                            "pg_relation_size('escala_tsv'), pg_relation_size('escala_trgm')").fetchone()
            saida.append({"linhas": tamanho, "tabela_mb": tam[0] >> 20, "indice_textual_mb": tam[1] >> 20,
                          "indice_trigrama_mb": tam[2] >> 20, "criar_textual_s": round(t1 - t0, 1),
                          "criar_trigrama_s": round(t2 - t1, 1), "textual": resumo(textual),
                          "trigrama_nas_linhas": {**resumo(trigrama), "acima_de_3s": estouros}})
            print(saida[-1], flush=True)
        c.execute("drop table bench_escala")
    return saida


def processo(textos, consultas):
    from src.precos.inteligencia import normalizacao, nucleo, relevancia
    from src.precos.inteligencia.plano import Vocabulario

    sorteio = random.Random(7)
    embaralhadas = sorteio.sample(textos, len(textos))
    vistas, crescimento, marcos = set(), [], {2500, 5000, 10000, 20000, 40000}
    for n, t in enumerate(embaralhadas, 1):
        vistas |= {p for p in re.findall(r"[a-z]{4,}", t)}
        if n in marcos:
            crescimento.append((n, len(vistas)))
    t0 = time.perf_counter()
    vocabulario = Vocabulario(vistas)
    montar_s = time.perf_counter() - t0
    erradas = []
    for palavra in sorteio.sample(sorted(p for p in vistas if len(p) > 6), 300):
        i = sorteio.randrange(1, len(palavra) - 1)
        erradas.append(palavra[:i] + palavra[i + 1:])
    tempos = []
    for palavra in erradas:
        t = time.perf_counter()
        vocabulario.parecida(palavra)
        tempos.append(time.perf_counter() - t)
    for f in (normalizacao.normalizar, normalizacao.medidas, nucleo.perfil):
        f.cache_clear()
    pares = sorteio.sample(textos, 3000)
    t0 = time.perf_counter()
    for n, t in enumerate(pares):
        relevancia.classificar(consultas[n % len(consultas)], t)
    frio = len(pares) / (time.perf_counter() - t0)
    k, b = potencia(*zip(*crescimento))
    return {"vocabulario_por_linhas": crescimento, "montar_vocabulario_s": round(montar_s, 2),
            "corrigir_palavra": resumo(tempos), "classificar_linhas_por_s": round(frio),
            "curva_do_vocabulario": {"k": round(k, 2), "expoente": round(b, 3)}}


def main():
    textos = [sem_acento(x["descricao"])[:600].replace("\\", " ") for x in corpus()]
    descricoes = [i.descricao for i in itens() if i.parte == "ajuste"]
    consultas = [" ".join(re.findall(r"[a-z]{4,}", sem_acento(d))[:3]) for d in descricoes][:20]
    medido = {"banco": banco(textos, consultas), "processo": processo(textos, descricoes)}
    curva = medido["processo"]["curva_do_vocabulario"]
    ultimo = medido["banco"][-1]
    projecao = {"aviso": "PROJEÇÃO, não medição: índice em proporção às linhas; vocabulário pela "
                         "curva ajustada em até 40 mil linhas reais, muito fora do intervalo medido",
                "alvos": [{"linhas": n,
                           "indice_textual_gb": round(ultimo["indice_textual_mb"] * n / ultimo["linhas"] / 1024, 1),
                           "indice_trigrama_gb": round(ultimo["indice_trigrama_mb"] * n / ultimo["linhas"] / 1024, 1),
                           "palavras_distintas": round(curva["k"] * n ** curva["expoente"], -3)}
                          for n in ALVOS]}
    (AQUI / "desempenho.json").write_text(json.dumps(
        {"medido": medido, "projetado": projecao}, ensure_ascii=False, indent=1), "utf-8")
    print(medido["processo"])
    print(projecao)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
