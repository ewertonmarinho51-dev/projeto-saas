#!/usr/bin/env python
"""
Mede um lote de cotação automática com FONTES REAIS — a régua do pacote
"cotação pronta para revisão" (26/11/2026).

Roda o caminho de produção (`cotacoes.pesquisar_em_lote`, item a item, com
a política do teto 5 e da barreira do CV ligadas) sobre o banco falso das
provas, contra as fontes públicas (Compras.gov e a busca nacional do PNCP).
Cada resposta das fontes é gravada num RECORTE em disco (`--recorte`): a
primeira execução consulta a rede; as seguintes repetem as MESMAS respostas
— é assim que duas versões do código se comparam sob as mesmas condições.
Consulta que o recorte ainda não tem (a versão nova pediu um termo novo)
vai à rede e entra no recorte; o JSON diz quantas foram.

Mede, por item e no lote: desfecho, preço proposto, quantidade na cesta,
CV exato, tempo, e as chamadas por fonte; a medida principal é "itens que
chegaram prontos sem edição humana ÷ itens importados".

Não grava em banco real, não usa credencial, não chama IA.

Uso:
    python scripts/medir_cotacao_lote.py --lote tests/fixtures/lote_cotacao_a.json \\
        --recorte "$TEMP/recorte_a.pkl" --saida docs/pesquisa-precos-2026-11/medicao/a-depois.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))


class Recorte:
    """Respostas das fontes por consulta, persistidas entre execuções."""

    def __init__(self, caminho: Path):
        self.caminho = caminho
        self.dados: dict = {}
        if caminho.exists():
            self.dados = pickle.loads(caminho.read_bytes())
        self.da_rede = 0
        self.do_recorte = 0

    def salvar(self) -> None:
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self.caminho.write_bytes(pickle.dumps(self.dados))


def _chave(fonte_id: str, consulta, modo: str = "") -> str:
    """`modo` separa o que a MESMA consulta traz quando a fonte procura em
    outro lugar (grupo pelo nome); vazio preserva os recortes já gravados."""
    campos = {k: str(v) for k, v in sorted(vars(consulta).items())}
    return hashlib.sha256(f"{fonte_id}{modo}|{json.dumps(campos, sort_keys=True)}".encode()).hexdigest()


class FonteGravada:
    """Envolve uma fonte real: responde do recorte ou consulta e grava."""

    def __init__(self, real, recorte: Recorte, offline: bool, completar: bool = False):
        self.real, self.recorte, self.offline = real, recorte, offline
        self.completar = completar
        self.consultas: list[dict] = []
        self.fonte = real.fonte
        self.chamadas = 0

    def pesquisar(self, consulta):
        chave = _chave(
            self.fonte.id, consulta,
            "|grupo_por_nome" if getattr(self.real, "grupo_por_nome", False) else "")
        t0 = time.monotonic()
        gravada = self.recorte.dados.get(chave)
        if gravada is not None and not (self.completar and gravada.houve_falha):
            self.recorte.do_recorte += 1
            return self._medida(gravada, t0, "recorte")
        if self.offline:
            from src.precos.fontes import ResultadoBusca
            r = ResultadoBusca(fonte=self.fonte)
            r.falhar("fora do recorte (modo offline)")
            return self._medida(r, t0, "ausente")
        self.chamadas += 1
        self.recorte.da_rede += 1
        resultado = self.real.pesquisar(consulta)
        # a falha entra MARCADA: a repetição offline a reproduz e
        # `--completar` volta a perguntar só por ela
        if not (resultado.houve_falha and gravada is not None):
            self.recorte.dados[chave] = resultado
        return self._medida(resultado, t0, "rede")

    def _medida(self, resultado, t0: float, origem: str):
        self.consultas.append({"fonte": self.fonte.id, "origem": origem,
                               "s": round(time.monotonic() - t0, 2),
                               "refs": len(resultado.referencias),
                               "falha": (resultado.falha or "")[:160]})
        return resultado


_GRUPOS = (
    ("produto diferente", ("produto diferente do item", "[barreira por atributo] ")),
    ("atributo não provado", ("atributo essencial não informado",)),
    ("embalagem", ("embalagem com", "quantas unidades vêm na embalagem", "[apresentação")),
    ("unidade sem conversão", ("unidade", "conversão", "sem preço")),
    ("abaixo do piso de semelhança", ("abaixo do piso",)),
    ("similar sem prova", ("disponível para inclusão manual, com o comparativo",)),
    ("preço atípico ou inválido", ("triagem", "desconsiderada", "atípic")),
    ("CV", ("coeficiente de variação", "CV de 25%")),
)


def _grupo(motivos: list[str]) -> str:
    texto = " | ".join(motivos)
    return next((g for g, marcas in _GRUPOS if any(m in texto for m in marcas)), "outro")


def _balanco(escolha) -> dict:
    """Quantas referências cada regra tirou, antes do corte de gravação."""
    fora: dict[str, int] = {}
    vistas = set()
    for r in [*escolha.descartadas, *escolha.retidas, *escolha.em_revisao_cv]:
        if id(r) in vistas:
            continue
        vistas.add(id(r))
        g = _grupo([str(m) for m in r.motivos])
        fora[g] = fora.get(g, 0) + 1
    validas = len(escolha.selecionadas) + len(escolha.excedentes) + len(escolha.em_revisao_cv)
    return {"tecnicamente_validas": validas,
            "descartadas": dict(sorted(fora.items(), key=lambda p: -p[1]))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lote", required=True)
    ap.add_argument("--recorte", required=True)
    ap.add_argument("--saida", default="")
    ap.add_argument("--paralelo", type=int, default=1,
                    help="itens por passo, ao mesmo tempo (o mesmo do worker)")
    ap.add_argument("--ligar", nargs="*", default=[],
                    help="flags a mais, além do teto e do saneamento (ex.: precos_cesta_coerente)")
    ap.add_argument("--completar", action="store_true",
                    help="volta à rede só pelas consultas que o recorte guarda como falha")
    ap.add_argument("--offline", action="store_true",
                    help="só o recorte: consulta ausente vira falha da fonte")
    args = ap.parse_args()

    import pytest  # noqa: F401 — o banco falso das provas vive em tests/

    from src import db
    from src.precos import cotacoes, estatistica
    from src.precos import repositorio as repo
    from src.precos.cesta import NA_CESTA
    from src.precos.compras_gov import ComprasGovAdapter
    from src.precos.pncp_nacional import PNCPNacional
    from tests.conftest import ClientePrecosFalso, TabelaPrecosFalsa

    # O banco falso das provas não é feito para threads: com o lote em
    # paralelo, cada operação dele passa por uma trava (o banco real é
    # concorrente; aqui só se mede a rede das fontes).
    import threading

    _trava = threading.Lock()
    _execute = TabelaPrecosFalsa.execute

    def _execute_travado(self):
        with _trava:
            return _execute(self)

    TabelaPrecosFalsa.execute = _execute_travado

    lote = json.loads(Path(args.lote).read_text(encoding="utf-8"))
    cliente = ClientePrecosFalso()
    for t in ("pesquisas_preco", "pesquisa_preco_itens", "pesquisa_preco_referencias",
              "pesquisa_preco_eventos", "pesquisa_preco_emissoes"):
        cliente.tabelas.setdefault(t, [])
    db.cliente_do_usuario = lambda: cliente
    ligadas = {"cotacao_automatica_teto", "precos_saneamento_pre_cesta", *args.ligar}
    db.flag_ativa = lambda nome: nome in ligadas
    cotacoes.hoje_da_execucao = lambda: datetime.fromisoformat(lote["data_corte"]).date()

    recorte = Recorte(Path(args.recorte))
    fontes = [FonteGravada(ComprasGovAdapter(
        grupo_por_nome="precos_grupo_por_nome" in args.ligar), recorte, args.offline, args.completar),
              FonteGravada(PNCPNacional(), recorte, args.offline, args.completar)]
    # a cesta de cada item, com o motivo de TODAS as referências (o banco só
    # guarda uma amostra) e o tempo da seleção
    escolhas: dict[str, dict] = {}
    _selecionar = estatistica.selecionar_cesta
    _barrar = estatistica.aplicar_barreira_cv
    _ultima = threading.local()

    def _selecionar_medido(*a, **k):
        t0 = time.monotonic()
        _ultima.cesta = _selecionar(*a, **k)
        _ultima.s = time.monotonic() - t0
        return _ultima.cesta

    def _barrar_medido(cesta, *a, **k):
        t0 = time.monotonic()
        saida = _barrar(cesta, *a, **k)
        _ultima.cv_s = time.monotonic() - t0
        escolhas[threading.get_ident()] = {
            **_balanco(cesta), "selecao_s": round(_ultima.s, 3),
            "coerencia_cv_s": round(_ultima.cv_s, 3)}
        return saida

    estatistica.selecionar_cesta = _selecionar_medido
    estatistica.aplicar_barreira_cv = _barrar_medido
    if args.paralelo > 1:
        ap.error("a medição por item é sequencial: use --paralelo 1")
    ctx = cotacoes.Contexto(auth_user_id="00000000-0000-4000-8000-000000000001",
                            secretaria_id=None)
    c = cotacoes.criar_cotacao(ctx, {"nome": lote["nome"], "data_base": lote["data_corte"],
                                     "perfil_normativo": lote.get("perfil", "lei_14133"),
                                     "filtros": lote.get("filtros", {})})
    cid = str(c["id"])
    for item in lote["itens"]:
        cotacoes.salvar_item(ctx, cid, {k: item[k] for k in ("descricao", "unidade", "quantidade")})
    ids = cotacoes.recorte_do_lote(cid, modo="automatico", fontes=fontes)

    inicio = time.monotonic()
    primeira = None
    linhas = []
    tentados: set[str] = set()
    while True:
        t0 = time.monotonic()
        escolhas.clear()
        for f in fontes:
            f.consultas.clear()
        resultados, restantes = cotacoes.pesquisar_em_lote(
            ctx, cid, modo="automatico", tamanho=max(1, args.paralelo), item_ids=ids,
            ja_tentados=tentados, fontes=fontes,
            **({"paralelo": args.paralelo} if args.paralelo > 1 else {}))
        for r in resultados:
            item = repo.obter_item(r.item_id)
            refs = repo.listar_referencias(r.item_id)
            cesta = [l for l in refs if l["status"] in NA_CESTA]
            pronto = cotacoes.proposta_apta(item) and r.desfecho == "pronto_para_revisao"
            if pronto and primeira is None:
                primeira = round(time.monotonic() - inicio, 1)
            barreira = r.barreira_cv or {}
            linhas.append({
                "numero": item["numero"], "descricao": item["descricao"],
                "unidade": item["unidade"], "desfecho": r.desfecho,
                "pronto": pronto, "preco": item.get("preco_estimado"),
                "na_cesta": len(cesta), "elegiveis": r.elegiveis, "brutas": r.brutas,
                "cv": barreira.get("cv_exibicao"), "segundos": round(time.monotonic() - t0, 1),
                "unicas": r.unicas,
                **(next(iter(escolhas.values()), None) or {
                    "tecnicamente_validas": 0, "descartadas": {},
                    "selecao_s": 0, "coerencia_cv_s": 0}),
                "coleta_s": r.coleta_s, "total_s": round(r.duracao_s, 2),
                "consultas": [c for f in fontes for c in f.consultas],
                "falhas_por_fonte": {k: 1 for k, v in (r.desfechos or {}).items()
                                     if v == "failure"},
                "embalagem": getattr(r, "embalagem", None) or {},
                "extras": r.motivos_extras,
                "ocorrencias": [str(o)[:160] for o in (r.ocorrencias or [])][:6],
                "cesta": [{"fonte": l["fonte_id"], "id": l["id_externo"],
                           "descricao": " ".join(l["descricao_original"].split())[:600],
                           "unidade": l["unidade_original"],
                           "valor": l["valor_unitario_normalizado"],
                           "link": l.get("referencia_externa") or ""} for l in cesta],
                "fora": [{"descricao": l["descricao_original"][:90], "status": l["status"],
                          "grupo": _grupo([str(m) for m in l.get("motivos") or []]),
                          "valor": l["valor_unitario_normalizado"],
                          "motivo": (l.get("motivos") or [""])[0][:160]}
                         for l in refs if l["status"] not in NA_CESTA][:12],
            })
        if restantes == 0 or not resultados:
            break
    recorte.salvar()
    prontos = sum(1 for l in linhas if l["pronto"])
    desfechos: dict[str, int] = {}
    for l in linhas:
        desfechos[l["desfecho"]] = desfechos.get(l["desfecho"], 0) + 1
    saida = {
        "lote": lote["nome"], "data_corte": lote["data_corte"],
        "perfil": lote.get("perfil", "lei_14133"),
        "versoes": {"barreira_cv": estatistica.VERSAO_BARREIRA_CV,
                    "equivalencia": __import__("src.precos.equivalencia", fromlist=["VERSAO"]).VERSAO},
        "medido_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "itens": len(lote["itens"]), "processados": len(linhas),
        "prontos": prontos, "taxa": round(prontos / max(1, len(lote["itens"])), 3),
        "desfechos": desfechos, "primeira_proposta_s": primeira,
        "paralelo": args.paralelo, "flags": sorted(ligadas),
        "falhas_de_fonte": {f.fonte.id: sum(1 for l in linhas for c in l["consultas"]
                                           if c["falha"] and c["fonte"] == f.fonte.id)
                            for f in fontes},
        "itens_com_falha": sum(1 for l in linhas if any(c["falha"] for c in l["consultas"])),
        "tempos": {k: round(sum(l[k] for l in linhas), 1) for k in
                   ("coleta_s", "selecao_s", "coerencia_cv_s", "total_s")},
        "http_429": sum(1 for l in linhas for o in l["ocorrencias"] if "429" in o),
        "duracao_s": round(time.monotonic() - inicio, 1),
        "chamadas_rede": {f.fonte.id: f.chamadas for f in fontes},
        "recorte": {"da_rede": recorte.da_rede, "do_recorte": recorte.do_recorte},
        "por_item": linhas,
    }
    texto = json.dumps(saida, ensure_ascii=False, indent=1, default=str)
    if args.saida:
        Path(args.saida).parent.mkdir(parents=True, exist_ok=True)
        Path(args.saida).write_text(texto, encoding="utf-8")
    print(json.dumps({k: v for k, v in saida.items() if k != "por_item"},
                     ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
