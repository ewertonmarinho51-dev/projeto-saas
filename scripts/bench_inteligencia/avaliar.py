#!/usr/bin/env python3
"""
Comparativo nos itens de TESTE, em duas etapas separadas de propósito:

    avaliar.py amostrar [2|3|4|5]   roda os sistemas, sorteia os pares a rotular e grava
                          `pares_teste.json` SEM dizer quem aceitou o quê
    avaliar.py medir [2|3|4|5]      lê `rotulos_teste.json` e calcula as medidas

Sorteio por item: até 16 pares entre os aceitos por QUALQUER sistema e até 4
entre os que nenhum aceitou. Dentro de cada estrato o sorteio é uniforme, então
os pares de um sistema que caíram na amostra são amostra uniforme dos dele.

A rodada 1 mediu as regras como estavam; os erros dela orientaram correções.
Por isso existe a rodada 2: os itens de TESTE que a primeira NÃO sorteou,
rotulados depois de as correções estarem congeladas em commit.
A rodada 3 mede a correção que a segunda pediu. Já não há item de TESTE novo:
os itens são descrições reais do PNCP sorteadas do recorte, com a própria linha
(e as de texto idêntico) fora dos candidatos. É OUTRA população, então ela se
compara entre sistemas, não com as rodadas 1 e 2. A rodada 4 repete a 3 com
outro sorteio, depois das correções que a 3 pediu. A rodada 5 repete com itens
que nem a 3 nem a 4 usaram, e acrescenta o sistema `vetado`: o que o motor de
hoje aceita, menos o que a camada nova CONTRADIZ (`relevancia.veto`).
"""
import json
import random
import re
import statistics
import sys
import time

import psycopg
from comum import (AQUI, DSN, Compras, Item, aceita_hoje, buscar_no_banco, carregar_banco,  # noqa: F401
                   catalogo, corpus, itens, recuperar_hoje, recuperar_novo, vocabulario_do_banco)

RODADA = next((int(a) for a in sys.argv[2:] if a in ("2", "3", "4", "5")), 1)
_SUFIXO = "" if RODADA == 1 else f"_{RODADA}"
PARES, ROTULOS = AQUI / f"pares_teste{_SUFIXO}.json", AQUI / f"rotulos_teste{_SUFIXO}.json"
RESULTADO = AQUI / f"resultado_teste{_SUFIXO}.json"
SISTEMAS = ("hoje", "hoje_provado", "vetado", "novo")
POR_LOTE, SEMENTE = 25, 20261224
DO_ACEITO, DO_RESTO = (16, 4) if RODADA < 3 else (8, 2) if RODADA == 3 else (10, 1)
DO_PNCP = {4: 36, 5: 45}.get(RODADA, 30)
LOTES = ("expediente", "construcao") if RODADA < 3 else ("pncp",)
_FORA = re.compile(r"\b(servi[cç]o|instala|loca[cç]|manuten|contrata|m[aã]o de obra|kit)", re.I)


def itens_do_pncp():
    """Descrição livre, de tamanho de item de planilha, com alguma medida; no
    máximo duas por primeira palavra, para uma família não dominar."""
    vistas, por_nome, saida = set(), {}, []
    for anterior in range(3, RODADA):        # o que já orientou correção fica fora
        vistas |= {i["item"].lower() for i in json.loads(
            (AQUI / f"pares_teste_{anterior}.json").read_text("utf-8"))}
    linhas = [x for x in corpus() if x["id_externo"].startswith("F")]
    random.Random(SEMENTE + RODADA).shuffle(linhas)
    for x in linhas:
        d = " ".join(x["descricao"].split())
        nome = d.split()[0].upper()
        if (not 25 <= len(d) <= 160 or ":" in d or not re.search(r"\d", d) or _FORA.search(d)
                or not x["unidade"] or d.lower() in vistas or por_nome.get(nome, 0) >= 2):
            continue
        vistas.add(d.lower())
        por_nome[nome] = por_nome.get(nome, 0) + 1
        saida.append(Item(f"P{len(saida) + 1}", d, x["unidade"], "pncp", "teste"))
        if len(saida) == DO_PNCP:
            return saida


def sortear_itens():
    if RODADA >= 3:
        return itens_do_pncp()
    sorteio = random.Random(SEMENTE)
    saida = []
    for lote in ("expediente", "construcao"):
        do_lote = sorted((i for i in itens() if i.parte == "teste" and i.lote == lote),
                         key=lambda i: i.id)
        primeira = sorteio.sample(do_lote, min(POR_LOTE, len(do_lote)))
        saida += primeira if RODADA == 1 else [i for i in do_lote if i not in primeira]
    return saida


def _igual(texto):
    return re.sub(r"\W+", "", texto).lower()


def rodar(escolhidos):
    """item → {"tempo": …, "linhas": {(descricao, unidade): {sistemas}}}"""
    from src.precos.catalogo import Catalogo
    from src.precos.inteligencia.relevancia import ACEITO, veto

    conexao = psycopg.connect(DSN)
    nomes, grupo_do_codigo = catalogo()
    linhas = corpus()
    if "--carregar" in sys.argv:
        carregar_banco(conexao, linhas)
    conexao.autocommit = True
    atual = Catalogo(arquivo_indice=None)
    atual._pdms = [{"codigo": n, "nome": n, "classe": ""} for n, _ in nomes]
    compras, vocabulario = Compras(linhas, grupo_do_codigo), vocabulario_do_banco(conexao)
    saida = {}
    for item in escolhidos:
        t0 = time.perf_counter()
        hoje = recuperar_hoje(conexao, compras, atual, item)
        t1 = time.perf_counter()
        aceitas = [x for x in hoje.values() if aceita_hoje(item, x, provado=False)]
        provadas = [x for x in aceitas if aceita_hoje(item, x, provado=True)]
        t2 = time.perf_counter()
        restam = [x for x in aceitas if not veto(
            item.descricao, x["descricao"], unidade_item=item.unidade,
            unidade_fonte=x["unidade"] or "")]
        t2b = time.perf_counter()
        novo, grupos = recuperar_novo(conexao, compras, nomes, grupo_do_codigo, vocabulario, item)
        t3 = time.perf_counter()
        pares: dict[tuple, set] = {}

        def somar(rotulo, linhas_):
            for x in linhas_:
                if RODADA >= 3 and _igual(x["descricao"]) == _igual(item.descricao):
                    continue
                chave = (" ".join(x["descricao"].split()), x["unidade"] or "")
                pares.setdefault(chave, set()).add(rotulo)

        somar("pool_hoje", hoje.values())
        somar("hoje", aceitas)
        somar("hoje_provado", provadas)
        somar("vetado", restam)
        somar("pool_novo", [c.linha for c in novo.candidatos])
        somar("novo", [c.linha for c in novo.candidatos if c.classe.decisao == ACEITO])
        saida[item.id] = {"pares": pares, "grupos": [g.nome for g in grupos],
                          "grupos_hoje": [g["codigo"] for g in atual.pdms_para(item.descricao)],
                          "tempo": {"recuperar_hoje": t1 - t0, "classificar_hoje": t2 - t1,
                                    "veto_sobre_hoje": t2b - t2,
                                    "novo_inteiro": t3 - t2b}}
    return saida


def amostrar() -> int:
    escolhidos = sortear_itens()
    corrida = rodar(escolhidos)
    sorteio = random.Random(SEMENTE)
    saida = []
    for item in escolhidos:
        pares = corrida[item.id]["pares"]
        aceitos = sorted(k for k, v in pares.items() if v & set(SISTEMAS))
        resto = sorted(k for k, v in pares.items() if not v & set(SISTEMAS))
        lista = sorteio.sample(aceitos, min(DO_ACEITO, len(aceitos))) \
            + sorteio.sample(resto, min(DO_RESTO, len(resto)))
        sorteio.shuffle(lista)
        saida.append({"id": item.id, "item": item.descricao, "unidade": item.unidade,
                      "pares": [list(p) for p in lista]})
    PARES.write_text(json.dumps(saida, ensure_ascii=False, indent=1), "utf-8")
    print(len(saida), "itens", sum(len(i["pares"]) for i in saida), "pares")
    return 0


def intervalo(acertos: int, total: int) -> tuple[float, float]:
    """Wilson 95 %."""
    if not total:
        return 0.0, 1.0
    z, p = 1.96, acertos / total
    meio = (p + z * z / (2 * total)) / (1 + z * z / total)
    raio = z * ((p * (1 - p) + z * z / (4 * total)) / total) ** 0.5 / (1 + z * z / total)
    return round(meio - raio, 3), round(meio + raio, 3)


def medir() -> int:
    escolhidos = sortear_itens()
    corrida = rodar(escolhidos)
    lote = {i.id: i.lote for i in escolhidos}
    amostra = {i["id"]: i for i in json.loads(PARES.read_text("utf-8"))}
    rotulos = json.loads(ROTULOS.read_text("utf-8"))["rotulos"]
    conta = {(s, L): {"certo": 0, "errado": 0, "duvida": 0, "itens3": 0, "itens3_limpos": 0,
                      "aceitos": 0, "certos_estimados": 0.0, "bons_no_pool": 0.0,
                      "bons_total": 0.0}
             for s in SISTEMAS for L in LOTES}
    for id_, dados in amostra.items():
        letras = rotulos[id_]
        assert len(letras) == len(dados["pares"]), (id_, len(letras), len(dados["pares"]))
        pares = corrida[id_]["pares"]
        rotulado = {tuple(p): r for p, r in zip(dados["pares"], letras)}
        aceitos = [k for k, v in pares.items() if v & set(SISTEMAS)]
        resto = [k for k in pares if k not in set(aceitos)]
        peso = {}
        for estrato in (aceitos, resto):
            sorteados = [k for k in estrato if k in rotulado]
            for k in sorteados:
                peso[k] = len(estrato) / len(sorteados)
        bons = sum(p for k, p in peso.items() if rotulado[k] == "S")
        for s in SISTEMAS:
            c = conta[s, lote[id_]]
            meus = [k for k, v in pares.items() if s in v]
            vistos = [rotulado[k] for k in meus if k in rotulado]
            certos = vistos.count("S")
            c["certo"] += certos
            c["errado"] += vistos.count("N")
            c["duvida"] += vistos.count("D")
            c["aceitos"] += len(meus)
            c["bons_total"] += bons
            c["certos_estimados"] += sum(p for k, p in peso.items()
                                         if rotulado[k] == "S" and s in pares[k])
            pool = "pool_novo" if s == "novo" else "pool_hoje"
            c["bons_no_pool"] += sum(p for k, p in peso.items()
                                     if rotulado[k] == "S" and pool in pares[k])
            # três ou mais descrições distintas é o que a cesta exige para fechar
            if len({k[0] for k in meus}) >= 3:
                c["itens3"] += 1
                c["itens3_limpos"] += bool(vistos) and not vistos.count("N") and certos >= min(
                    3, len(vistos))
    tempos = {k: [corrida[i]["tempo"][k] for i in corrida] for k in
              ("recuperar_hoje", "classificar_hoje", "veto_sobre_hoje", "novo_inteiro")}
    saida = {"itens": len(amostra), "pares_rotulados": sum(map(len, rotulos.values())),
             "medidas": [], "tempo_por_item_s": {
                 k: {"mediana": round(statistics.median(v), 3),
                     "p95": round(sorted(v)[int(len(v) * .95) - 1], 3)} for k, v in tempos.items()}}
    for s in SISTEMAS:
        for L in (*LOTES, "total"):
            c = conta[s, L] if L != "total" else {
                k: sum(conta[s, L_][k] for L_ in LOTES) for k in conta[s, LOTES[0]]}
            n = c["certo"] + c["errado"]
            saida["medidas"].append({
                "sistema": s, "lote": L, "aceitos": c["aceitos"], "amostra": n + c["duvida"],
                "certos": c["certo"], "falsos_positivos": c["errado"], "duvida": c["duvida"],
                "precisao": round(c["certo"] / n, 3) if n else None,
                "precisao_ic95": intervalo(c["certo"], n),
                "cobertura_dos_bons": round(c["certos_estimados"] / c["bons_total"], 3),
                "bons_recuperados_no_pool": round(c["bons_no_pool"] / c["bons_total"], 3),
                "itens_com_3": c["itens3"], "itens_com_3_sem_erro": c["itens3_limpos"]})
    RESULTADO.write_text(json.dumps(saida, ensure_ascii=False, indent=1), "utf-8")
    for m in saida["medidas"]:
        print(m)
    print(saida["tempo_por_item_s"])
    return 0


if __name__ == "__main__":
    raise SystemExit({"amostrar": amostrar, "medir": medir}[sys.argv[1]]())
