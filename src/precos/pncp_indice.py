"""
Índice de resultados homologados do PNCP — piloto da busca por descrição.

O PNCP não tem busca de item por descrição (ver `pncp.py`). O que ele tem,
nos canais oficiais, é o caminho de cima para baixo:

    /api/consulta/v1/contratacoes/publicacao    (por UF, modalidade e data)
    /api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/itens
    /api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/itens/{n}/resultados

Este módulo percorre esse caminho FORA do clique do usuário, num job
limitado e retomável (`Coletor`), e guarda o unitário homologado de cada
item num índice. A busca do usuário (`PNCPIndice`) só lê o índice: nenhuma
chamada externa na hora da pesquisa.

O que entra no índice é o que `pncp._referencia_do_resultado` aceita — a
MESMA conferência da consulta por contratação: resultado não cancelado,
em real, com unitário × quantidade = total — mais item HOMOLOGADO, com
descrição e unidade. O que não passa fica contado por motivo, não gravado.

Compras.gov de fora, por padrão: a contratação publicada pelo próprio
Compras.gov já chega pela fonte de preços praticados; indexá-la gastaria o
orçamento de chamadas com preço que a pesquisa já tem. O piloto existe
para trazer o que vem de OUTRAS plataformas (Portal de Compras Públicas,
BNC, Compras Pará, sistemas municipais). A fusão de `busca` continua
valendo para o que escapar: a mesma compra conta uma vez.

Pessoa física: nome e documento de fornecedor PF não são gravados.

Nada aqui conhece Supabase: o armazém é injetado (`ArmazemEmMemoria` nas
provas e na medição de bancada; o de banco mora em `scripts/indexar_pncp.py`).
"""

from __future__ import annotations

import contextvars
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Protocol

from . import evidencia, pncp
from .fontes import Capacidade, Consulta, FontePesquisaPreco, ResultadoBusca

VERSAO_COLETOR = "2026-11-10.pncp-indice.1"
# o que o Compras.gov pode corrigir sem mudar a chave: só se pula a releitura
# de uma compra se tudo isso bater com o gravado (v7)
CAMPOS_CONFERIDOS = ("valor_unitario", "quantidade", "data_resultado", "fornecedor_cnpj")

# `usuarioNome` da contratação: o sistema que a publicou no PNCP.
PLATAFORMA_COMPRAS_GOV = "Compras.gov.br"
# Pregão eletrônico (6) e pregão presencial (7) — onde há disputa de preço
# por item e resultado homologado publicado. A DISPENSA (8) saiu em
# 11/11/2026: na conferência da 1ª rodada do Pará, dispensas de Tratamento
# Fora do Domicílio traziam NOME DE PACIENTE na descrição do item. Volta só
# quando houver filtro de dado pessoal na coleta. Contratação de modalidade
# fora desta lista não tem item lido, nem quando já estava na fila.
MODALIDADES_PADRAO = (6, 7)
SITUACAO_ITEM_HOMOLOGADO = 2
PAGINA_DESCOBERTA = 50
PAGINA_ITENS = 500
TENTATIVAS_POR_CONTRATACAO = 3
# A descoberta vai por DATA DE PUBLICAÇÃO. Medido em 10/11/2026 com a mesma
# consulta do Pará: `/contratacoes/publicacao` respondeu em 1 s;
# `/contratacoes/atualizacao` levou 24 s e, na tentativa seguinte, HTTP 500
# aos 51 s. Como a homologação vem depois da publicação, cada janela nova
# RECUA `REVISITA_DIAS` sobre a anterior: a contratação já vista volta para
# a fila quando o `dataAtualizacaoGlobal` dela mudou. 120 dias desde
# 11/11/2026 (eram 45): a 1ª rodada, de 30 dias, achou boa parte dos pregões
# ainda sem homologação — o resultado sai semanas depois da publicação.
ROTA_DESCOBERTA = "/contratacoes/publicacao"
REVISITA_DIAS = 120

# Estados da contratação no índice
PENDENTE = "pendente"            # descoberta (ou atualizada): falta ler itens
COLETADA = "coletada"            # todos os itens homologados lidos
SEM_RESULTADO = "sem_resultado"  # ainda sem item homologado; volta se atualizar
FORA_DO_PILOTO = "fora_do_piloto"   # publicada pelo Compras.gov
FALHA = "falha"                  # esgotou as tentativas
# Achada pela BUSCA POR TERMO (`Coletor.indexar_termo`, 0043): só os itens
# que casaram com os termos lidos (`resumo.termos`). `atualizacao_global`
# fica vazia de propósito: se a descoberta regional a encontrar, a versão
# "difere", e ela volta à fila para a leitura completa.
PARCIAL = "parcial"

# Busca por termo: os termos voltam à fila depois deste prazo (o pregão
# novo do mesmo item aparece), e antes dele quando a busca falhou.
TERMO_REBUSCA_DIAS = 7
# termo de item que ficou SEM preço: o pregão novo dele é procurado todo dia
TERMO_REBUSCA_SEM_PRECO_DIAS = 1
TERMO_FALHA_HORAS = 6
TERMO_TENTATIVAS_BUSCA = 3       # cada uma com as tentativas de `_json`
TERMO_ESPERA_BUSCA_S = 5.0
TERMO_CONTRATACOES = 16
TERMO_ITENS_POR_CONTRATACAO = 3
# janela de PUBLICAÇÃO da busca por termo: cobre a janela de pesquisa mais
# longa que a lei admite para contratação similar (1 ano, IN 65/2021, art.
# 5º, II) e a folga entre publicação e resultado
TERMO_PUBLICACAO_DIAS = 365 + 120

ITEM_NAO_HOMOLOGADO = "ITEM_NAO_HOMOLOGADO"
# julgado por maior desconto: o "unitário" publicado é percentual, não preço
CRITERIO_MAIOR_DESCONTO = "CRITERIO_MAIOR_DESCONTO_NAO_E_PRECO"
# Na revisita, o resultado indexado antes não voltou como homologado
# conferível: cancelado, revogado ou corrigido depois da coleta.
MOTIVO_REVISITA = ("não confirmado na revisita da contratação (resultado "
                   "cancelado, revogado ou corrigido no PNCP depois da "
                   "coleta)")
RESULTADO_NAO_CONFERIVEL = "RESULTADO_CANCELADO_OU_TOTAL_INCOERENTE"


# ---------------------------------------------------------------------------
# Texto de busca — o mesmo dos dois lados (coletor e consulta)
# ---------------------------------------------------------------------------
def texto_de_busca(descricao: str) -> str:
    """Sem acento e em minúsculas: "AÇÚCAR" e "acucar" são a mesma busca."""
    from .compras_gov import _sem_acento

    return " ".join(_sem_acento(descricao or "").lower().split())


def termos_da_consulta(consulta: Consulta, maximo: int = 12) -> list[str]:
    """Palavras significativas da descrição e dos sinônimos, sem acento."""
    from .compras_gov import _tokens

    termos: list[str] = []
    for texto in (consulta.descricao, *consulta.termos_alternativos):
        for palavra in sorted(_tokens(texto), key=lambda p: (-len(p), p)):
            palavra = palavra.lower()
            if palavra.isalnum() and palavra not in termos:
                termos.append(palavra)
    return termos[:maximo]


# ---------------------------------------------------------------------------
# Medida do item (flag `precos_busca_por_medida`)
# ---------------------------------------------------------------------------
# Medido no índice de produção em 22/12/2026 (50 linhas por consulta; conta
# as que trazem a medida do item): envelope 260MMX360MM 7 → 50; fita
# adesiva 12X40 1 → 36; bloco 38X50 16 → 40; colchete Nº 10, grampo 24/10,
# espiral 33MM, fita métrica 150CM: 50 de 50 com nome + medida.
_UNIDADE = r"(?:MM|CM|M|GR|G|KG|ML|L)"
_NUMERO = r"\d+(?:[.,]\d+)?"
_COMPOSTA = re.compile(
    rf"(?<![\w/.,])({_NUMERO})\s*{_UNIDADE}?\s*[X×]\s*({_NUMERO})\s*{_UNIDADE}?"
    rf"(?:\s*[X×]\s*({_NUMERO})\s*{_UNIDADE}?)?(?![\w/])")
_SIMPLES = re.compile(rf"(?<![\w/.,])({_NUMERO})(\s*)({_UNIDADE})(?![\w/])")
# "Nº" sai do NFKD como "No" (o ordinal vira "o" minúsculo depois do upper)
_NUMERACAO = re.compile(r"(?<![A-Za-z0-9])N\s*[Oo°]?\s*\.?\s*(\d+)(?![\w/])")
_FRACAO = re.compile(r"(?<![\w/])(\d+/\d+)(?![\w/])")
_COM_UNIDADE = re.compile(rf"^({_NUMERO}){_UNIDADE}$")
PALAVRAS_DO_NOME = 3


def _titulo(descricao: str) -> str:
    """O que vem antes de "ESPECIFICAÇÃO": nome e medida, sem o caderno."""
    from .compras_gov import _sem_acento

    texto = _sem_acento(descricao)
    return texto.split("ESPECIFICA", 1)[0]


def _num(valor: str) -> str:
    return valor.replace(",", ".")


def medidas(texto: str) -> list[tuple[str, str]]:
    """
    (termo para o índice, número para o casamento) de cada medida.

    Composta ("260MMX360MM", "12 X 40") vira os números soltos — o índice
    guarda "260 x 360" como dois lexemas; colada à unidade ("33MM") fica
    como está, que é como o índice a guarda; "Nº 10" vira "10"; fração
    ("24/10") fica inteira.
    """
    from .compras_gov import _sem_acento

    resto = _sem_acento(texto)
    achadas: list[tuple[str, str]] = []
    for m in _COMPOSTA.finditer(resto):
        achadas.extend((_num(n), _num(n)) for n in m.groups() if n)
    resto = _COMPOSTA.sub(" ", resto)
    for m in _SIMPLES.finditer(resto):
        numero = _num(m.group(1))
        termo = numero if m.group(2) else f"{numero}{m.group(3)}".lower()
        achadas.append((termo, numero))
    resto = _SIMPLES.sub(" ", resto)
    for m in _NUMERACAO.finditer(resto):
        achadas.append((m.group(1), m.group(1)))
    for m in _FRACAO.finditer(resto):
        achadas.append((m.group(1), m.group(1)))
    vistas: list[tuple[str, str]] = []
    for par in achadas:
        if par not in vistas:
            vistas.append(par)
    return vistas


def grupo_da_medida(descricao: str) -> list[str]:
    """
    O nome do item (as primeiras palavras do título) e a medida dele.

    Vazio quando o título não tem medida ou não tem nome: sem medida, o
    grupo seria a descrição de novo; sem nome, uma busca por número solto.
    """
    termos_medida = [t for t, _ in medidas(_titulo(descricao))]
    nome = _nome(descricao)
    if not nome or not termos_medida:
        return []
    return nome + [t for t in termos_medida if t not in nome]


def chaves_de_casamento(texto: str) -> set[str]:
    """
    Palavras do registro para o filtro grosseiro, com a medida normalizada:
    "33MM", "33 MM" e "260 X 360" casam com o termo "33mm"/"260" da busca.
    """
    from .compras_gov import _tokens

    chaves = {_chave(t) for t in _tokens(texto)}
    return chaves | {_sem_zero(numero) for _, numero in medidas(texto)}


def _sem_zero(numero: str) -> str:
    """"02" e "2" são a mesma numeração no casamento."""
    return str(int(numero)) if numero.isdigit() else numero


def _chave(termo: str) -> str:
    termo = termo.upper()
    m = _COM_UNIDADE.match(termo)
    return _sem_zero(_num(m.group(1)) if m else termo)


def termos_da_retentativa(termos: list[str], descricao: str,
                          quantos: int) -> list[str]:
    """
    Menos palavras quando o banco esgota o tempo — o NOME do item primeiro.

    As 6 mais longas de "FITA ADESIVA 12X40. ESPECIFICAÇÃO: transparente,
    resistente, plástico uniforme..." eram "transparente resistente
    plástico uniforme adesiva adesivo": sem "fita", 0 de 50 linhas com a
    medida (medido em produção, 22/12/2026).
    """
    nome = [t for t in _nome(descricao) if t in termos]
    medida = [t for t in termos if t not in nome and any(c.isdigit() for c in t)]
    resto = [t for t in termos if t not in nome and t not in medida]
    return (nome + medida + resto)[:quantos]


def _nome(descricao: str) -> list[str]:
    from .compras_gov import _tokens

    nome: list[str] = []
    for palavra in _titulo(descricao).replace(",", " ").replace(";", " ").split():
        palavra = palavra.strip(".:")
        if palavra.isalpha() and palavra in _tokens(palavra) and \
                palavra.lower() not in nome:
            nome.append(palavra.lower())
        if len(nome) == PALAVRAS_DO_NOME:
            break
    return nome


# Grupos consultados por item: a descrição e até 4 variantes. Cada grupo é
# uma chamada à RPC (o índice é local, sem rede externa).
MAX_GRUPOS = 5


def grupos_da_consulta(consulta: Consulta, maximo: int = 12, *,
                       por_medida: bool = False) -> list[list[str]]:
    """
    Uma lista de palavras POR VARIANTE — descrição primeiro, depois cada
    termo alternativo. A lista achatada (`termos_da_consulta`) juntava tudo
    e cortava em 12 palavras ordenadas por tamanho: uma descrição longa
    ocupava as 12 vagas e o sinônimo nunca chegava ao índice.

    `por_medida`: logo depois da descrição entra o grupo curto do nome e
    da medida (`grupo_da_medida`), quando o título tem medida.
    """
    from .compras_gov import _tokens

    grupos: list[list[str]] = []
    for texto in (consulta.descricao, *consulta.termos_alternativos):
        palavras: list[str] = []
        for palavra in sorted(_tokens(texto), key=lambda p: (-len(p), p)):
            palavra = palavra.lower()
            if palavra.isalnum() and palavra not in palavras:
                palavras.append(palavra)
        palavras = palavras[:maximo]
        if palavras and palavras not in grupos:
            grupos.append(palavras)
    if por_medida:
        curto = grupo_da_medida(consulta.descricao)
        if curto and curto not in grupos:
            grupos.insert(1 if grupos else 0, curto)
    return grupos[:MAX_GRUPOS]


# ---------------------------------------------------------------------------
# Linhas do índice
# ---------------------------------------------------------------------------
_CAMPOS_DA_CONTRATACAO = (
    "numeroControlePNCP", "linkSistemaOrigem", "modalidadeId", "modalidadeNome",
    "usuarioNome", "anoCompra", "sequencialCompra", "numeroCompra", "processo",
    "srp", "dataAtualizacaoGlobal", "dataPublicacaoPncp", "situacaoCompraNome")
_CAMPOS_DO_ITEM = (
    "numeroItem", "descricao", "unidadeMedida", "quantidade",
    "materialOuServico", "catalogoCodigoItem", "criterioJulgamentoNome",
    "situacaoCompraItem", "situacaoCompraItemNome", "valorUnitarioEstimado")


def resumo_da_contratacao(contratacao: dict) -> dict:
    """Só o que a referência e a evidência usam — nada de texto livre longo."""
    resumo = {k: contratacao.get(k) for k in _CAMPOS_DA_CONTRATACAO}
    orgao = contratacao.get("orgaoEntidade") or {}
    unidade = contratacao.get("unidadeOrgao") or {}
    resumo["orgaoEntidade"] = {k: orgao.get(k) for k in
                               ("cnpj", "razaoSocial", "esferaId", "poderId")}
    resumo["unidadeOrgao"] = {k: unidade.get(k) for k in
                              ("ufSigla", "municipioNome", "codigoIbge",
                               "nomeUnidade")}
    return resumo


def _sem_pessoa_fisica(resultado: dict) -> dict:
    """Fornecedor PF: nome e documento não seguem adiante (`evidencia`)."""
    if str(resultado.get("tipoPessoa") or "").upper() == "PJ" and \
            evidencia.cnpj_ou_nada("J", resultado.get("niFornecedor")):
        return dict(resultado)
    return {**resultado, "niFornecedor": None,
            "nomeRazaoSocialFornecedor": None}


def linha_do_resultado(contratacao: dict, item: dict, resultado: dict
                       ) -> tuple[dict | None, str]:
    """
    (linha do índice, "") quando o resultado prova um preço homologado;
    (None, motivo) quando não prova. Os motivos são estáveis.
    """
    if item.get("situacaoCompraItem") != SITUACAO_ITEM_HOMOLOGADO:
        return None, ITEM_NAO_HOMOLOGADO
    if pncp.julgado_por_desconto(item):
        return None, CRITERIO_MAIOR_DESCONTO
    if not str(item.get("descricao") or "").strip():
        return None, evidencia.SEM_DESCRICAO
    if not str(item.get("unidadeMedida") or "").strip():
        return None, evidencia.SEM_UNIDADE
    resultado = _sem_pessoa_fisica(resultado)
    resumo = resumo_da_contratacao(contratacao)
    item_resumido = {k: item.get(k) for k in _CAMPOS_DO_ITEM}
    referencia = pncp._referencia_do_resultado(resumo, item_resumido, resultado)
    if referencia is None:
        return None, RESULTADO_NAO_CONFERIVEL
    bruto = {"contratacao": resumo, "item": item_resumido,
             "resultado": resultado}
    return {
        "id_externo": referencia.id_externo,
        "numero_controle": resumo["numeroControlePNCP"],
        "numero_item": int(item.get("numeroItem") or 0),
        "sequencial_resultado": int(resultado.get("sequencialResultado") or 1),
        "descricao": referencia.descricao_original,
        "descricao_busca": texto_de_busca(referencia.descricao_original),
        "unidade": referencia.unidade_original,
        "quantidade": format(referencia.quantidade_original, "f"),
        "valor_unitario": format(referencia.valor_unitario_original, "f"),
        "valor_total": str(resultado.get("valorTotalHomologado")),
        "data_resultado": referencia.data_resultado.isoformat()
        if referencia.data_resultado else None,
        # a data publicada era impossível: qual foi e o que valeu (0053)
        "data_resultado_corrigida": referencia.bruto.get("data_resultado_corrigida"),
        "uf": referencia.uf, "municipio": referencia.municipio,
        "orgao": referencia.orgao,
        "orgao_cnpj": resumo["orgaoEntidade"].get("cnpj"),
        "plataforma": resumo.get("usuarioNome"),
        "id_compra_origem": referencia.bruto.get("idCompraOrigem"),
        "fornecedor_cnpj": referencia.ni_fornecedor,
        "codigo_catalogo": referencia.codigo_catalogo,
        "bruto": bruto,
        "hash_linha": evidencia.hash_da_linha(bruto),
        "versao_coletor": VERSAO_COLETOR,
    }, ""


def referencia_da_linha(linha: dict):
    """Linha do índice → `Referencia` HOMOLOGADA, pela conferência de sempre."""
    bruto = linha.get("bruto") or {}
    referencia = pncp._referencia_do_resultado(
        bruto.get("contratacao") or {}, bruto.get("item") or {},
        bruto.get("resultado") or {})
    if referencia is None:
        return None
    referencia.bruto["indice"] = {
        "versao_coletor": linha.get("versao_coletor"),
        "coletado_em": linha.get("coletado_em"),
        "plataforma": linha.get("plataforma"),
        "hash_linha": linha.get("hash_linha")}
    return referencia


# ---------------------------------------------------------------------------
# Armazém
# ---------------------------------------------------------------------------
class Armazem(Protocol):
    def cursor(self, uf: str, modalidade: int) -> dict | None: ...

    def salvar_cursor(self, uf: str, modalidade: int, **campos) -> None: ...

    def contratacao(self, numero_controle: str) -> dict | None: ...

    def salvar_contratacao(self, numero_controle: str, **campos) -> None: ...

    def pendentes(self, limite: int) -> list[dict]: ...

    def gravar_resultados(self, linhas: list[dict]) -> None: ...

    def invalidar(self, numero_controle: str, *, manter: set[str],
                  itens: set[int] | None, motivo: str) -> int: ...

    def buscar(self, termos: list[str], *, uf: str | None, desde: date | None,
               ate: date | None, limite: int) -> list[dict]: ...

    # busca por termo (0043)
    def registrar_termos(self, nucleos: list[str]) -> int: ...

    def termos_para_buscar(self, limite: int) -> list[dict]: ...

    def salvar_termo(self, nucleo: str, **campos) -> None: ...


class ArmazemEmMemoria:
    """Índice em memória, opcionalmente espelhado num arquivo JSON — o
    mesmo contrato do banco, para as provas e para a medição de bancada."""

    def __init__(self, arquivo=None) -> None:
        self._arquivo = arquivo
        self.cursores: dict[str, dict] = {}
        self.contratacoes: dict[str, dict] = {}
        self.resultados: dict[str, dict] = {}
        self.termos: dict[str, dict] = {}
        self.descricoes: list[str] = []      # o que `pesquisa_preco_itens` daria
        self.recusas: dict[tuple, dict] = {}  # (fonte, registro, motivo) -> linha (0060)
        self.agora = lambda: datetime.now(timezone.utc)
        if arquivo is not None and arquivo.exists():
            dados = json.loads(arquivo.read_text(encoding="utf-8"))
            self.cursores = dados.get("cursores", {})
            self.contratacoes = dados.get("contratacoes", {})
            self.resultados = dados.get("resultados", {})
            self.termos = dados.get("termos", {})

    def persistir(self) -> None:
        if self._arquivo is not None:
            self._arquivo.write_text(json.dumps(
                {"cursores": self.cursores, "contratacoes": self.contratacoes,
                 "resultados": self.resultados, "termos": self.termos},
                ensure_ascii=False), encoding="utf-8")

    def registrar_termos(self, nucleos):
        novos = 0
        for nucleo in nucleos:
            if nucleo and nucleo not in self.termos:
                self.termos[nucleo] = {"nucleo": nucleo, "buscado_em": None,
                                       "proxima_busca": None, "falhas": 0}
                novos += 1
        return novos

    def termos_para_buscar(self, limite):
        agora = self.agora().isoformat()
        prontos = [t for t in self.termos.values()
                   if not t.get("proxima_busca") or t["proxima_busca"] <= agora]
        # nunca buscado primeiro; depois, o que espera há mais tempo
        prontos.sort(key=lambda t: (t.get("buscado_em") is not None,
                                    str(t.get("proxima_busca") or "")))
        return prontos[:limite]

    def salvar_termo(self, nucleo, **campos):
        self.termos[nucleo] = {**self.termos.get(nucleo, {"nucleo": nucleo}),
                               **campos}

    def descricoes_cotadas(self, dias, limite=2000):
        return list(self.descricoes)[:limite]

    def descricoes_sem_preco(self, dias, limite=2000):
        return list(getattr(self, "sem_preco", []))[:limite]

    def cursor(self, uf, modalidade):
        return self.cursores.get(f"{uf}:{modalidade}")

    def salvar_cursor(self, uf, modalidade, **campos):
        chave = f"{uf}:{modalidade}"
        self.cursores[chave] = {**self.cursores.get(chave, {}), **campos}

    def contratacao(self, numero_controle):
        return self.contratacoes.get(numero_controle)

    def salvar_contratacao(self, numero_controle, **campos):
        atual = self.contratacoes.get(numero_controle,
                                      {"numero_controle": numero_controle})
        self.contratacoes[numero_controle] = {**atual, **campos}

    def pendentes(self, limite):
        fila = [c for c in self.contratacoes.values()
                if c.get("estado") == PENDENTE]
        # quem já tem homologação publicada primeiro; depois, as mais recentes
        fila.sort(key=lambda c: str(c.get("atualizacao_global") or ""),
                  reverse=True)
        fila.sort(key=lambda c: not c.get("tem_homologacao"))   # estável
        return fila[:limite]

    def vigentes(self, ids):
        """As chaves dadas que já estão no índice e vigentes, com o que o
        Compras.gov pode corrigir sem mudar a chave (v7)."""
        return {i: {k: self.resultados[i].get(k) for k in CAMPOS_CONFERIDOS}
                for i in ids
                if i in self.resultados and self.resultados[i].get("vigente", True)}

    def gravar_recusas(self, linhas):
        """Mesmo contrato da 0060: a chave (fonte, registro, motivo) deduplica."""
        agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for linha in linhas:
            chave = (linha["fonte"], linha["registro"], linha["motivo"])
            primeira = (self.recusas.get(chave) or {}).get("primeira_em", agora)
            self.recusas[chave] = {**linha, "primeira_em": primeira, "ultima_em": agora}

    def gravar_resultados(self, linhas):
        """Grava e conta: inseridas (chave nova), atualizadas (conteúdo ou
        vigência mudou) e inalteradas (já estava igual — não reescreve)."""
        agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        contagem = {"inseridas": 0, "atualizadas": 0, "inalteradas": 0}
        for linha in linhas:
            atual = self.resultados.get(linha["id_externo"])
            if atual is None:
                contagem["inseridas"] += 1
            elif atual.get("hash_linha") == linha.get("hash_linha") and atual.get("vigente", True):
                contagem["inalteradas"] += 1
                continue
            else:
                contagem["atualizadas"] += 1
            self.resultados[linha["id_externo"]] = {
                "coletado_em": agora, **linha, "vigente": True,
                "invalidado_em": None, "invalidado_motivo": ""}
        return contagem

    def invalidar(self, numero_controle, *, manter, itens, motivo):
        agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        feitas = 0
        for linha in self.resultados.values():
            if linha.get("numero_controle") != numero_controle \
                    or linha["id_externo"] in manter \
                    or linha.get("vigente", True) is False \
                    or (itens is not None
                        and int(linha.get("numero_item") or 0) not in itens):
                continue
            linha.update(vigente=False, invalidado_em=agora,
                         invalidado_motivo=motivo)
            feitas += 1
        return feitas

    def buscar(self, termos, *, uf=None, desde=None, ate=None, limite=50):
        procurados = set(termos)
        achados = []
        for linha in self.resultados.values():
            if linha.get("vigente", True) is False:
                continue
            if uf and (linha.get("uf") or "").upper() != uf.upper():
                continue
            data = str(linha.get("data_resultado") or "")[:10]
            if desde and (not data or data < desde.isoformat()):
                continue
            if ate and data and data > ate.isoformat():
                continue
            comuns = len(procurados & set(
                str(linha.get("descricao_busca") or "").replace(",", " ")
                .replace(";", " ").split()))
            if comuns:
                achados.append((comuns, data, linha))
        # mais termos em comum primeiro; empate, o resultado mais recente
        achados.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [linha for _, _, linha in achados[:limite]]


# ---------------------------------------------------------------------------
# Coletor — o job limitado e retomável
# ---------------------------------------------------------------------------
class OrcamentoEsgotado(Exception):
    """O limite de chamadas da rodada acabou. Não é erro: é a parada."""


@dataclass
class Rodada:
    """O que UMA execução do coletor fez — vai para o relato e para a trilha."""

    chamadas: int = 0
    paginas: int = 0
    descobertas: int = 0          # contratações vistas na descoberta
    novas: int = 0                # entraram (ou voltaram) como pendentes
    fora_do_piloto: int = 0
    contratacoes_lidas: int = 0
    itens_lidos: int = 0
    resultados: int = 0           # linhas brutas de resultado lidas
    validos: int = 0              # gravados no índice
    invalidados: int = 0          # saíram da busca na revisita
    quarentena: Counter = field(default_factory=Counter)
    falhas: list[str] = field(default_factory=list)
    interrompida: bool = False    # parou pelo orçamento; a próxima continua

    def para_registro(self) -> dict:
        saida = dict(vars(self))
        saida["quarentena"] = dict(self.quarentena)
        return saida


def _abrir_url(url: str) -> str:
    requisicao = urllib.request.Request(
        url, headers={"Accept": "application/json",
                      "User-Agent": "GovDocs/pesquisa-precos"})
    with urllib.request.urlopen(requisicao, timeout=pncp.TIMEOUT_S) as resposta:
        return resposta.read().decode("utf-8")


class Coletor:
    """
    Descobre contratações e lê os resultados homologados, dentro de um
    orçamento de chamadas. Todo o estado mora no armazém: parar no meio e
    rodar de novo continua de onde parou — página da descoberta, e item
    da contratação.
    """

    def __init__(self, armazem: Armazem, *, abrir_url: Callable[[str], str] = _abrir_url,
                 max_chamadas: int = 200, pausa_s: float = 0.2,
                 dormir: Callable[[float], None] = time.sleep,
                 incluir_compras_gov: bool = False,
                 modalidades=MODALIDADES_PADRAO) -> None:
        self.armazem = armazem
        self._modalidades = frozenset(int(m) for m in modalidades)
        self._abrir = abrir_url
        self._max = max_chamadas
        self._pausa = pausa_s
        self._dormir = dormir
        self._incluir_compras_gov = incluir_compras_gov
        self.rodada = Rodada()

    # -- rede ---------------------------------------------------------------
    def _json(self, url: str):
        """JSON da URL, com recuo em 429/5xx. Erro definitivo → `ErroFonte`."""
        from .fontes import ErroFonte

        recuo = pncp.RECUO_INICIAL_S
        for tentativa in range(1, pncp.TENTATIVAS + 1):
            if self.rodada.chamadas >= self._max:
                raise OrcamentoEsgotado
            self.rodada.chamadas += 1
            if self._pausa:
                self._dormir(self._pausa)
            try:
                corpo = self._abrir(url)
                return json.loads(corpo) if corpo.strip() else None
            except urllib.error.HTTPError as erro:
                if erro.code == 204:
                    return None
                if erro.code in (429, 500, 502, 503, 504) and \
                        tentativa < pncp.TENTATIVAS:
                    self._dormir(recuo)
                    recuo *= 2
                    continue
                raise ErroFonte(f"PNCP HTTP {erro.code}") from erro
            except (urllib.error.URLError, TimeoutError, OSError) as erro:
                if tentativa < pncp.TENTATIVAS:
                    self._dormir(recuo)
                    recuo *= 2
                    continue
                raise ErroFonte("PNCP não respondeu") from erro
            except json.JSONDecodeError as erro:
                raise ErroFonte("PNCP devolveu resposta não-JSON") from erro
        raise ErroFonte("PNCP não respondeu")

    # -- descoberta ---------------------------------------------------------
    def descobrir(self, uf: str, *, modalidades=None,
                  ate: date | None = None, dias: int = 30,
                  revisita_dias: int = REVISITA_DIAS,
                  recomecar: bool = False) -> Rodada:
        """
        Percorre as contratações publicadas da UF, modalidade a modalidade.

        Incremental: a primeira janela é `dias` para trás; depois de
        concluída, a próxima vai até `ate` e recua `revisita_dias` sobre a
        anterior, para alcançar o que foi homologado depois de publicado
        (o registro é idempotente, e só volta à fila o que mudou).
        Interrompida, retoma na página em que parou. `recomecar` ignora o
        cursor e refaz a janela inteira de `dias` — para alargar a janela de
        um índice que já existe. Sem `modalidades`, as do coletor.
        """
        from .fontes import ErroFonte

        ate = ate or date.today()
        if modalidades is None:
            modalidades = sorted(self._modalidades)
        try:
            for modalidade in modalidades:
                self._descobrir_modalidade(uf.upper(), int(modalidade), ate,
                                           dias, revisita_dias, recomecar)
        except OrcamentoEsgotado:
            self.rodada.interrompida = True
        except ErroFonte as erro:
            self.rodada.falhas.append(f"descoberta {uf}: {erro}")
        return self.rodada

    def _descobrir_modalidade(self, uf: str, modalidade: int, ate: date,
                              dias: int, revisita_dias: int,
                              recomecar: bool = False) -> None:
        cursor = None if recomecar else self.armazem.cursor(uf, modalidade)
        if cursor is None:
            inicio, fim, pagina = ate - timedelta(days=dias), ate, 1
        elif cursor.get("concluido"):
            anterior = date.fromisoformat(str(cursor["data_final"])[:10])
            if anterior >= ate:
                return                     # esta janela já foi percorrida
            inicio = anterior - timedelta(days=revisita_dias)
            fim, pagina = ate, 1
        else:
            inicio = date.fromisoformat(str(cursor["data_inicial"])[:10])
            fim = date.fromisoformat(str(cursor["data_final"])[:10])
            pagina = int(cursor.get("proxima_pagina") or 1)
        while True:
            self.armazem.salvar_cursor(
                uf, modalidade, data_inicial=inicio.isoformat(),
                data_final=fim.isoformat(), proxima_pagina=pagina,
                concluido=False)
            consulta = urllib.parse.urlencode({
                "dataInicial": inicio.strftime("%Y%m%d"),
                "dataFinal": fim.strftime("%Y%m%d"),
                "codigoModalidadeContratacao": modalidade, "uf": uf,
                "pagina": pagina, "tamanhoPagina": PAGINA_DESCOBERTA})
            dados = self._json(
                f"{pncp.BASE}{ROTA_DESCOBERTA}?{consulta}") or {}
            self.rodada.paginas += 1
            for contratacao in dados.get("data") or []:
                self._registrar_descoberta(contratacao)
            if not dados.get("data") or \
                    int(dados.get("paginasRestantes") or 0) <= 0:
                break
            pagina += 1
        self.armazem.salvar_cursor(uf, modalidade, proxima_pagina=1,
                                   concluido=True)

    def _registrar_descoberta(self, contratacao: dict) -> None:
        controle = str(contratacao.get("numeroControlePNCP") or "")
        if pncp.controle_da_entrada(controle) is None:
            return
        self.rodada.descobertas += 1
        atualizacao = str(contratacao.get("dataAtualizacaoGlobal") or "")
        anterior = self.armazem.contratacao(controle)
        if anterior and anterior.get("atualizacao_global") == atualizacao \
                and anterior.get("estado") != PENDENTE:
            return                          # já vista nesta mesma versão
        plataforma = str(contratacao.get("usuarioNome") or "")
        fora = ((plataforma == PLATAFORMA_COMPRAS_GOV
                 and not self._incluir_compras_gov)
                or not self._no_piloto(contratacao.get("modalidadeId")))
        if fora:
            self.rodada.fora_do_piloto += 1
        else:
            self.rodada.novas += 1
        unidade = contratacao.get("unidadeOrgao") or {}
        self.armazem.salvar_contratacao(
            controle, uf=unidade.get("ufSigla"),
            modalidade_id=contratacao.get("modalidadeId"),
            plataforma=plataforma, atualizacao_global=atualizacao,
            tem_homologacao=bool(contratacao.get("valorTotalHomologado")),
            estado=FORA_DO_PILOTO if fora else PENDENTE,
            tentativas=0, itens_lidos_ate=0, resultados_validos=0, erro="",
            resumo=resumo_da_contratacao(contratacao))

    def _no_piloto(self, modalidade) -> bool:
        try:
            return int(modalidade) in self._modalidades
        except (TypeError, ValueError):
            return False                    # sem modalidade: não se lê

    # -- coleta -------------------------------------------------------------
    def coletar(self, max_contratacoes: int = 50) -> Rodada:
        """
        Lê itens e resultados das contratações pendentes, até o orçamento.

        Pendente de modalidade fora do piloto (a dispensa que entrou na fila
        antes de sair da lista) vai para `FORA_DO_PILOTO` sem chamada à
        fonte e não ocupa vaga de `max_contratacoes`.
        """
        from .fontes import ErroFonte

        for contratacao in self._fila(max_contratacoes):
            controle = contratacao["numero_controle"]
            try:
                self._coletar_contratacao(contratacao)
            except OrcamentoEsgotado:
                self.rodada.interrompida = True
                break
            except ErroFonte as erro:
                tentativas = int(contratacao.get("tentativas") or 0) + 1
                self.armazem.salvar_contratacao(
                    controle, tentativas=tentativas, erro=str(erro)[:200],
                    estado=FALHA if tentativas >= TENTATIVAS_POR_CONTRATACAO
                    else PENDENTE)
                self.rodada.falhas.append(f"{controle}: {erro}")
        return self.rodada

    def _fila(self, max_contratacoes: int):
        """Pendentes do piloto, até `max_contratacoes`; as de fora saem da
        fila no caminho. Cada contratação aparece uma vez por rodada (a que
        falhou e voltou a `PENDENTE` fica para a próxima)."""
        vistas: set[str] = set()
        entregues = 0
        while entregues < max_contratacoes:
            lote = [c for c in self.armazem.pendentes(max_contratacoes - entregues
                                                      + len(vistas))
                    if c["numero_controle"] not in vistas]
            if not lote:
                return
            for contratacao in lote:
                vistas.add(contratacao["numero_controle"])
                if not self._no_piloto(contratacao.get("modalidade_id")):
                    self.rodada.fora_do_piloto += 1
                    self.armazem.salvar_contratacao(
                        contratacao["numero_controle"], estado=FORA_DO_PILOTO,
                        erro="modalidade fora do piloto")
                    continue
                entregues += 1
                yield contratacao
                if entregues >= max_contratacoes:
                    return

    def _itens(self, base: str) -> list[dict]:
        itens: list[dict] = []
        pagina = 1
        while True:
            lote = self._json(
                f"{base}?pagina={pagina}&tamanhoPagina={PAGINA_ITENS}") or []
            itens.extend(lote)
            if len(lote) < PAGINA_ITENS:
                return itens
            pagina += 1

    # -- busca por termo (0043) ---------------------------------------------
    def indexar_termo(self, nucleo: str, *, hoje: date | None = None,
                      max_contratacoes: int = TERMO_CONTRATACOES,
                      itens_por_contratacao: int = TERMO_ITENS_POR_CONTRATACAO
                      ) -> dict:
        """
        Busca NACIONAL do portal pelo núcleo de um item cotado. De cada
        pregão achado lê só os itens que casam (`pncp_nacional.aceitar_item`)
        e grava os resultados pela mesma `linha_do_resultado` da coleta
        regional — mesma conferência, mesma quarentena.

        Não relê o que já está no índice por inteiro (coletada, ou na fila
        da coleta regional), nem a contratação parcial que já leu este
        termo. Publicada pelo Compras.gov fica fora, como na regional (a
        fonte do Compras.gov já a traz). `OrcamentoEsgotado` sobe: quem
        chama não marca o termo, e a próxima rodada o refaz.
        """
        from . import pncp_nacional as nacional
        from .fontes import ErroFonte

        hoje = hoje or date.today()
        desde = hoje - timedelta(days=TERMO_PUBLICACAO_DIAS)
        consulta = urllib.parse.urlencode(nacional.parametros_da_busca(
            nucleo, modalidades=sorted(self._modalidades)))
        # a busca do portal derruba a conexão em ~metade das chamadas sob
        # uso contínuo (medido em 11/11/2026: "Connection was reset", termo
        # qualquer; a mesma chamada passa depois). Mais fôlego que o padrão.
        for tentativa in range(1, TERMO_TENTATIVAS_BUSCA + 1):
            try:
                dados = self._json(f"{nacional.BUSCA}?{consulta}")
                break
            except ErroFonte:
                if tentativa == TERMO_TENTATIVAS_BUSCA:
                    raise
                self._dormir(TERMO_ESPERA_BUSCA_S * tentativa)
        if not isinstance(dados, dict) or not isinstance(dados.get("items"), list):
            raise ErroFonte("a busca do PNCP mudou de formato")
        aceitar = nacional.aceitar_item(nucleo)
        relato = {"achadas": 0, "lidas": 0, "puladas": 0, "validos": 0}
        vistas: set[str] = set()
        for hit in dados["items"]:
            controle = nacional.controle_aceito(
                hit, modalidades=self._modalidades, desde=desde)
            if not controle or controle in vistas:
                continue
            if len(vistas) >= max_contratacoes:
                break
            vistas.add(controle)
            relato["achadas"] += 1
            anterior = self.armazem.contratacao(controle)
            if self._ja_indexada(anterior, nucleo) or (
                    str(hit.get("usuario_nome") or "") == PLATAFORMA_COMPRAS_GOV
                    and not self._incluir_compras_gov):
                relato["puladas"] += 1
                continue
            relato["validos"] += self._indexar_parcial(
                controle, hit, anterior, nucleo, aceitar, itens_por_contratacao)
            relato["lidas"] += 1
        return relato

    @staticmethod
    def _ja_indexada(anterior: dict | None, nucleo: str) -> bool:
        if anterior is None:
            return False
        estado = anterior.get("estado")
        if estado == PARCIAL:
            return nucleo in ((anterior.get("resumo") or {}).get("termos") or [])
        # sem_resultado: a regional leu quando ainda não havia resultado
        return estado != SEM_RESULTADO

    def _indexar_parcial(self, controle: str, hit: dict, anterior: dict | None,
                         nucleo: str, aceitar, maximo: int) -> int:
        from . import pncp_nacional as nacional

        resumo = resumo_da_contratacao(nacional.contratacao_do_resultado(hit))
        termos = list(((anterior or {}).get("resumo") or {}).get("termos") or [])
        cnpj, ano, seq = pncp.controle_da_entrada(controle)
        base = f"{pncp.BASE_PNCP}/orgaos/{cnpj}/compras/{ano}/{seq}/itens"
        # a contratação entra ANTES dos resultados (chave estrangeira), com
        # os termos JÁ lidos: interrompida aqui, a próxima rodada a relê
        self.armazem.salvar_contratacao(
            controle, uf=resumo["unidadeOrgao"].get("ufSigla"),
            modalidade_id=resumo.get("modalidadeId"),
            plataforma=resumo.get("usuarioNome") or "", atualizacao_global="",
            tem_homologacao=True, estado=PARCIAL, erro="",
            resumo={**resumo, "termos": termos})
        itens = self._itens(base)
        candidatos = sorted(
            (i for i in itens if i.get("temResultado")
             and (aceitar is None or aceitar(str(i.get("descricao") or "")))),
            key=lambda i: int(i.get("numeroItem") or 0))[:maximo]
        validos = int((anterior or {}).get("resultados_validos") or 0)
        gravados = 0
        for item in candidatos:
            numero = int(item.get("numeroItem") or 0)
            gravar = []
            for resultado in self._json(f"{base}/{numero}/resultados") or []:
                self.rodada.resultados += 1
                linha, motivo = linha_do_resultado(resumo, item, resultado)
                if linha is None:
                    self.rodada.quarentena[motivo] += 1
                else:
                    gravar.append(linha)
            if gravar:
                self.armazem.gravar_resultados(gravar)
            gravados += len(gravar)
            self.rodada.itens_lidos += 1
        self.rodada.validos += gravados
        self.rodada.contratacoes_lidas += 1
        self.armazem.salvar_contratacao(
            controle, itens=len(itens), resultados_validos=validos + gravados,
            resumo={**resumo, "termos": sorted({*termos, nucleo})},
            coletada_em=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        return gravados

    def _coletar_contratacao(self, contratacao: dict) -> None:
        controle = contratacao["numero_controle"]
        cnpj, ano, seq = pncp.controle_da_entrada(controle)
        base = f"{pncp.BASE_PNCP}/orgaos/{cnpj}/compras/{ano}/{seq}/itens"
        itens = self._itens(base)
        lidos_ate = int(contratacao.get("itens_lidos_ate") or 0)
        # leitura COMPLETA (primeira, ou revisita depois de atualização):
        # no fim, o que estava no índice e não foi confirmado agora sai da
        # busca. Retomada no meio só invalida item a item — os anteriores
        # foram confirmados na rodada que parou.
        completa = lidos_ate == 0
        fila = sorted((i for i in itens if i.get("temResultado")
                       and int(i.get("numeroItem") or 0) > lidos_ate),
                      key=lambda i: int(i.get("numeroItem") or 0))
        resumo = contratacao.get("resumo") or {}
        validos = int(contratacao.get("resultados_validos") or 0)
        confirmados: set[str] = set()
        for item in fila:
            numero = int(item.get("numeroItem") or 0)
            linhas = self._json(f"{base}/{numero}/resultados") or []
            gravar = []
            for resultado in linhas:
                self.rodada.resultados += 1
                linha, motivo = linha_do_resultado(resumo, item, resultado)
                if linha is None:
                    self.rodada.quarentena[motivo] += 1
                else:
                    gravar.append(linha)
            if gravar:
                self.armazem.gravar_resultados(gravar)
            do_item = {linha["id_externo"] for linha in gravar}
            confirmados |= do_item
            self.rodada.invalidados += self.armazem.invalidar(
                controle, manter=do_item, itens={numero},
                motivo=MOTIVO_REVISITA)
            validos += len(gravar)
            self.rodada.validos += len(gravar)
            self.rodada.itens_lidos += 1
            # o ponto de retomada é o item: parar aqui não relê os anteriores
            self.armazem.salvar_contratacao(
                controle, itens_lidos_ate=numero, resultados_validos=validos)
        if completa:
            # item que perdeu o resultado (cancelado, revogado, corrigido)
            # nem entra na fila: sai da busca aqui
            self.rodada.invalidados += self.armazem.invalidar(
                controle, manter=confirmados, itens=None,
                motivo=MOTIVO_REVISITA)
        self.rodada.contratacoes_lidas += 1
        com_resultado = any(i.get("temResultado") for i in itens)
        self.armazem.salvar_contratacao(
            controle, estado=COLETADA if com_resultado else SEM_RESULTADO,
            itens=len(itens), resultados_validos=validos, erro="",
            coletada_em=datetime.now(timezone.utc).isoformat(
                timespec="seconds"))


# ---------------------------------------------------------------------------
# Fonte de preço — só lê o índice
# ---------------------------------------------------------------------------
Buscador = Callable[..., list]


# Retentativa do índice com menos palavras quando o banco esgota o tempo
# (57014 — `statement_timeout` de 8 s do PostgREST).
TERMOS_NA_RETENTATIVA = 6


def tempo_esgotado(erro: BaseException) -> bool:
    """O banco cancelou a consulta por tempo (código 57014)."""
    texto = f"{getattr(erro, 'code', '')} {erro}".lower()
    return "57014" in texto or "statement timeout" in texto


# Instante da última busca do item (menos a sobreposição), posto pelo lote
# automático quando a flag `precos_busca_indice_novos` está ligada: a fonte
# soma às linhas de sempre as que ENTRARAM no índice depois dele (0065).
NOVOS_DESDE: contextvars.ContextVar[datetime | None] = contextvars.ContextVar(
    "pncp_indice_novos_desde", default=None)


class PNCPIndice(FontePesquisaPreco):
    """
    Resultados homologados do PNCP por DESCRIÇÃO, lidos do índice.

    Mesma identidade de fonte do PNCP (`pncp`): a fusão entre portais e o
    link de verificação são os da consulta por contratação. O filtro
    grosseiro é o do Compras.gov (metade dos termos); quem ranqueia e
    monta a cesta continua sendo o motor comum.
    """

    fonte = pncp.FONTE_PNCP
    capacidades = frozenset({Capacidade.PRECO, Capacidade.EVIDENCIA})

    def __init__(self, buscar: Buscador, buscar_novos: Callable | None = None,
                 *, por_medida: bool = False) -> None:
        from .fontes import com_memoria

        # a fase seguinte da expansão não repete a consulta da anterior
        self._buscar = com_memoria(buscar)
        self._buscar_novos = buscar_novos
        self._por_medida = por_medida

    def _casa(self, termos: list[str], descricao: str) -> bool:
        """Metade dos termos no registro — com a medida normalizada se a flag."""
        from .compras_gov import _casa, _tokens

        if not self._por_medida:
            return _casa({t.upper() for t in termos}, _tokens(descricao))
        return _casa({_chave(t) for t in termos}, chaves_de_casamento(descricao))

    def pesquisar(self, consulta: Consulta) -> ResultadoBusca:
        resultado = ResultadoBusca(fonte=self.fonte)
        grupos = grupos_da_consulta(consulta, por_medida=self._por_medida)
        if not grupos:
            return resultado.registrar(
                "PNCP: descrição sem termo pesquisável no índice")
        # uma consulta POR VARIANTE, cada uma com o seu próprio corte de
        # relevância; a linha entra se casar com qualquer variante
        vistas: dict[str, dict] = {}
        casou: set[str] = set()
        for termos in grupos:
            try:
                resultado.chamadas += 1
                linhas = self._buscar(termos, uf=consulta.uf,
                                      desde=consulta.data_inicial,
                                      ate=consulta.data_final,
                                      limite=consulta.limite)
            except Exception as erro:  # noqa: BLE001 — índice fora não derruba a busca
                linhas = None
                if tempo_esgotado(erro) and len(termos) > TERMOS_NA_RETENTATIVA:
                    # 14/12/2026: descrição longa (9+ palavras) estoura os 8 s
                    # do banco; com as 6 palavras mais longas a mesma busca
                    # volta em < 1 s (medido em produção nos 5 itens que
                    # ainda falhavam). Uma tentativa só, e fica registrado.
                    termos = (termos_da_retentativa(
                        termos, consulta.descricao, TERMOS_NA_RETENTATIVA)
                        if self._por_medida else termos[:TERMOS_NA_RETENTATIVA])
                    try:
                        resultado.chamadas += 1
                        linhas = self._buscar(termos, uf=consulta.uf,
                                              desde=consulta.data_inicial,
                                              ate=consulta.data_final,
                                              limite=consulta.limite)
                        resultado.registrar(
                            "PNCP: descrição longa demais para o índice no "
                            f"tempo; buscada pelas {TERMOS_NA_RETENTATIVA} "
                            "palavras mais longas")
                    except Exception as erro_de_novo:  # noqa: BLE001
                        erro = erro_de_novo
                if linhas is None:
                    return resultado.falhar(
                        "o índice do PNCP não respondeu agora "
                        f"({type(erro).__name__}); a pesquisa continua nas "
                        "demais fontes")
            if not isinstance(linhas, list):
                return resultado.falhar("o índice do PNCP devolveu resposta "
                                        "inesperada")
            for linha in linhas:
                if not isinstance(linha, dict) or linha.get("vigente") is False:
                    continue
                chave = str(linha.get("id_externo") or id(linha))
                vistas.setdefault(chave, linha)
                if self._casa(termos, str(linha.get("descricao") or "")):
                    casou.add(chave)
        self._somar_novos(consulta, grupos, vistas, casou, resultado)
        recusadas = 0
        for chave, linha in vistas.items():
            if chave not in casou:
                continue
            referencia = referencia_da_linha(linha)
            if referencia is None:
                recusadas += 1
                continue
            resultado.referencias.append(referencia)
        if recusadas:
            resultado.registrar(
                f"PNCP: {recusadas} registro(s) do índice sem preço "
                "conferível foram ignorados")
        return resultado

    def _somar_novos(self, consulta, grupos, vistas, casou, resultado) -> None:
        """
        O que entrou no índice depois da última busca do item (0065), além
        do top N de relevância: um preço importado hoje fora dos 50 mais
        relevantes da base inteira chegava à "novidade" e sumia de novo na
        busca. Falha aqui não derruba a fonte (as linhas de sempre já
        vieram): fica registrada e o item volta na próxima rodada.
        """
        desde = NOVOS_DESDE.get()
        if desde is None or self._buscar_novos is None:
            return
        somadas = 0
        for termos in grupos:
            try:
                resultado.chamadas += 1
                linhas = self._buscar_novos(termos, visivel_desde=desde, uf=consulta.uf,
                                            desde=consulta.data_inicial,
                                            ate=consulta.data_final, limite=consulta.limite)
            except Exception as erro:  # noqa: BLE001
                resultado.registrar(
                    "PNCP: preços que entraram no índice desde a última busca não "
                    f"puderam ser consultados agora ({type(erro).__name__})")
                return
            if not isinstance(linhas, list):
                return
            for linha in linhas:
                if not isinstance(linha, dict) or linha.get("vigente") is False:
                    continue
                chave = str(linha.get("id_externo") or id(linha))
                if chave not in vistas:
                    somadas += 1
                vistas.setdefault(chave, linha)
                if self._casa(termos, str(linha.get("descricao") or "")):
                    casou.add(chave)
        if somadas:
            resultado.registrar(
                f"PNCP: {somadas} registro(s) que entraram no índice desde a última "
                "busca somados aos mais relevantes")

    def healthcheck(self) -> bool:
        try:
            return isinstance(self._buscar(["papel"], uf=None, desde=None,
                                           ate=None, limite=1), list)
        except Exception:  # noqa: BLE001
            return False
