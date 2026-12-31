"""
Contratos de domínio da governança e qualidade documental (Fase 1 do
pacote_governanca_qualidade_documental_v1 / prompt V5).

Este módulo é a FUNDAÇÃO OBSERVÁVEL: define os formatos, validações e
hashes dos registros que as fases seguintes produzem — fatos canônicos
(F2), regras e decisões do motor de conhecimento (F3), explicações
(F4), consistência (F5), score (F6) e aprendizado (F7). Nenhuma tela
ou fluxo muda nesta fase.

Princípios do pacote aplicados aqui:
  - decisão DETERMINÍSTICA e REPRODUZÍVEL: input_hash/output_hash sobre
    JSON canônico (mesmas entradas ⇒ mesmo hash, sempre — KQ-014);
  - regra publicada é IMUTÁVEL: editar = derivar nova versão;
  - a IA nunca resolve conflito jurídico em silêncio: condições são
    estruturadas (ALL/ANY/NOT) e avaliadas por código (F3);
  - feedback SEMPRE anonimizado antes da curadoria (KQ-009);
  - todas as flags nascem DESLIGADAS (comportamento v4 idêntico).
"""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# Feature flags do pacote V5 (config_app: flag_<nome>; default OFF)
# ---------------------------------------------------------------------------
FLAG_FATOS = "canonical_facts"
FLAG_MOTOR_SHADOW = "knowledge_engine_shadow"
FLAG_MOTOR_ATIVO = "knowledge_engine_active"
FLAG_EXPLICACOES = "explanations"
FLAG_CONSISTENCIA = "process_consistency"
FLAG_SCORE_SHADOW = "confidence_score_shadow"
FLAG_SCORE_GATE = "confidence_emission_gate"
FLAG_APRENDIZADO_CAPTURA = "institutional_learning_capture"
FLAG_APRENDIZADO_PUBLICACAO = "institutional_learning_publish"

FLAGS_V5 = (
    FLAG_FATOS, FLAG_MOTOR_SHADOW, FLAG_MOTOR_ATIVO, FLAG_EXPLICACOES,
    FLAG_CONSISTENCIA, FLAG_SCORE_SHADOW, FLAG_SCORE_GATE,
    FLAG_APRENDIZADO_CAPTURA, FLAG_APRENDIZADO_PUBLICACAO,
)

# ---------------------------------------------------------------------------
# Vocabulários fechados
# ---------------------------------------------------------------------------
TIPOS_FATO = ("texto", "numero", "booleano", "lista", "objeto")
STATUS_FATO = ("extraido", "confirmado", "disputado", "substituido")

CAMADAS = ("nacional", "controle", "plataforma", "municipio",
           "secretaria", "processo")
# precedência: índice MAIOR vence (processo > … > nacional)

STATUS_REGRA = ("DRAFT", "UNDER_REVIEW", "PUBLISHED", "REVOKED",
                "SUPERSEDED")

OPERADORES_LOGICOS = ("ALL", "ANY", "NOT")
OPERADORES_FOLHA = ("EQ", "NEQ", "GT", "GTE", "LT", "LTE", "IN",
                    "CONTAINS", "EXISTS")

TIPOS_ACAO = (
    "INCLUIR_CLAUSULA", "EXCLUIR_CLAUSULA", "EXIGIR_PARAMETRO",
    "EXIGIR_CAMPO", "SELECIONAR_FAMILIA", "ATIVAR_VALIDACAO",
    "BLOQUEAR_EMISSAO", "ALERTA",
)

ESTADOS_FEEDBACK = (
    "CAPTURED", "NORMALIZED", "UNDER_REVIEW", "APPROVED_FOR_SHADOW",
    "SHADOW_VALIDATED", "PUBLISHED", "DEPRECATED", "REJECTED",
)
_TRANSICOES_FEEDBACK = {
    "CAPTURED": {"NORMALIZED", "REJECTED"},
    "NORMALIZED": {"UNDER_REVIEW", "REJECTED"},
    "UNDER_REVIEW": {"APPROVED_FOR_SHADOW", "REJECTED"},
    "APPROVED_FOR_SHADOW": {"SHADOW_VALIDATED", "REJECTED"},
    "SHADOW_VALIDATED": {"PUBLISHED", "REJECTED"},
    "PUBLISHED": {"DEPRECATED"},
    "DEPRECATED": set(),
    "REJECTED": set(),
}


class ErroContrato(Exception):
    """Registro fora do contrato de domínio — nunca persiste."""


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Hash canônico (reprodutibilidade — KQ-014)
# ---------------------------------------------------------------------------
def hash_canonico(dados) -> str:
    """
    SHA-256 do JSON canônico (chaves ordenadas, sem espaços): a MESMA
    entrada produz o MESMO hash em qualquer execução ou máquina.
    """
    canonico = json.dumps(dados, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    return hashlib.sha256(canonico.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Fato canônico (F2 consome)
# ---------------------------------------------------------------------------
def novo_fato(processo_id: str | None, path: str, valor, tipo: str,
              fonte: str, status: str = "extraido",
              confianca: float = 0.5, versao: int = 1,
              substitui: str | None = None) -> dict:
    if tipo not in TIPOS_FATO:
        raise ErroContrato(f"tipo de fato inválido: {tipo!r}")
    if status not in STATUS_FATO:
        raise ErroContrato(f"status de fato inválido: {status!r}")
    if not path.strip():
        raise ErroContrato("fato sem path estruturado")
    if not fonte.strip():
        raise ErroContrato(f"fato {path!r} sem fonte — fato material "
                           "não pode nascer sem origem")
    fato = {
        "processo_id": processo_id,
        "path": path.strip(),
        "tipo": tipo,
        "valor": valor,
        "fonte": fonte,
        "status": status,
        "confianca": max(0.0, min(1.0, float(confianca))),
        "versao": versao,
        "substitui": substitui,
    }
    fato["hash"] = hash_canonico(
        {k: fato[k] for k in ("path", "tipo", "valor", "versao")})
    return fato


# ---------------------------------------------------------------------------
# Condições estruturadas (ALL/ANY/NOT) — validação de forma; o
# AVALIADOR entra na F3 e o construtor visual do V6 reutiliza o formato
# ---------------------------------------------------------------------------
def validar_condicao(condicao: dict, _caminho: str = "condicao") -> list[str]:
    """Lista de violações de forma (vazia = bem-formada)."""
    if not isinstance(condicao, dict) or not condicao:
        return [f"{_caminho}: deve ser um objeto não vazio"]
    if "op" in condicao:
        op = condicao.get("op")
        if op not in OPERADORES_LOGICOS:
            return [f"{_caminho}: operador lógico inválido {op!r}"]
        filhos = condicao.get("children")
        if not isinstance(filhos, list) or not filhos:
            return [f"{_caminho}: {op} exige lista children não vazia"]
        if op == "NOT" and len(filhos) != 1:
            return [f"{_caminho}: NOT exige exatamente 1 filho"]
        erros = []
        for i, filho in enumerate(filhos):
            erros += validar_condicao(filho, f"{_caminho}.children[{i}]")
        return erros
    # folha: field/operator/value
    erros = []
    if not str(condicao.get("field") or "").strip():
        erros.append(f"{_caminho}: folha sem field")
    operador = condicao.get("operator")
    if operador not in OPERADORES_FOLHA:
        erros.append(f"{_caminho}: operador de folha inválido {operador!r}")
    if operador != "EXISTS" and "value" not in condicao:
        erros.append(f"{_caminho}: folha sem value")
    return erros


def nova_regra(chave_estavel: str, camada: str, condicao: dict,
               acoes: list[dict], prioridade: int = 100,
               versao: int = 1, status: str = "DRAFT",
               fontes: list | None = None, justificativa: str = "",
               vigencia_inicio: str | None = None,
               vigencia_fim: str | None = None) -> dict:
    if camada not in CAMADAS:
        raise ErroContrato(f"camada inválida: {camada!r}")
    if status not in STATUS_REGRA:
        raise ErroContrato(f"status de regra inválido: {status!r}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,}", chave_estavel or ""):
        raise ErroContrato(
            "chave_estavel inválida (minúsculas, dígitos, ., _, -)")
    if erros := validar_condicao(condicao):
        raise ErroContrato("condição malformada: " + "; ".join(erros))
    if not acoes:
        raise ErroContrato("regra sem ações")
    for i, acao in enumerate(acoes):
        if acao.get("type") not in TIPOS_ACAO:
            raise ErroContrato(
                f"ações[{i}]: tipo inválido {acao.get('type')!r}")
    regra = {
        "chave_estavel": chave_estavel,
        "versao": versao,
        "status": status,
        "camada": camada,
        "prioridade": int(prioridade),
        "condicao": condicao,
        "acoes": acoes,
        "vigencia_inicio": vigencia_inicio,
        "vigencia_fim": vigencia_fim,
        "fontes": list(fontes or []),
        "justificativa": justificativa,
    }
    regra["hash"] = hash_canonico(
        {k: regra[k] for k in ("chave_estavel", "versao", "camada",
                               "prioridade", "condicao", "acoes")})
    return regra


def regra_editavel(regra: dict) -> bool:
    """Publicada/revogada é IMUTÁVEL — editar = derivar nova versão."""
    return regra.get("status") in ("DRAFT", "UNDER_REVIEW")


def derivar_nova_versao(regra: dict) -> dict:
    """Cópia editável (DRAFT) com versão incrementada — jamais in-place."""
    nova = {k: v for k, v in regra.items() if k not in ("id", "hash")}
    nova["versao"] = int(regra.get("versao", 1)) + 1
    nova["status"] = "DRAFT"
    nova["hash"] = hash_canonico(
        {k: nova[k] for k in ("chave_estavel", "versao", "camada",
                              "prioridade", "condicao", "acoes")})
    return nova


# ---------------------------------------------------------------------------
# Decisão (append-only, reproduzível) — trilha da explicabilidade
# ---------------------------------------------------------------------------
def nova_decisao(processo_id: str | None, tipo_decisao: str,
                 resultado: dict, regras: list[dict],
                 fatos: list[dict], fontes: list | None = None,
                 explicacao: dict | None = None, documento: str = "",
                 ator_tipo: str = "sistema") -> dict:
    """
    Registro de decisão: aponta as VERSÕES de regras e fatos usadas e
    sela entrada/saída com hash canônico. Reexecutar com as mesmas
    versões produz o mesmo input_hash — e deve produzir o mesmo
    output_hash (reprodutibilidade auditável, KQ-014).
    """
    regras_versoes = sorted(
        ({"chave": r["chave_estavel"], "versao": r["versao"],
          "hash": r.get("hash", "")} for r in (regras or [])),
        key=lambda item: (item["chave"], item["versao"]))
    fatos_versoes = sorted(
        ({"path": f["path"], "versao": f["versao"],
          "hash": f.get("hash", "")} for f in (fatos or [])),
        key=lambda item: (item["path"], item["versao"]))
    entrada = {"tipo": tipo_decisao, "documento": documento,
               "regras": regras_versoes, "fatos": fatos_versoes,
               "fontes": sorted(fontes or [], key=str)}
    return {
        "processo_id": processo_id,
        "documento": documento,
        "tipo_decisao": tipo_decisao,
        "resultado": resultado,
        "regras_versoes": regras_versoes,
        "fatos_versoes": fatos_versoes,
        "fontes": entrada["fontes"],
        "explicacao": explicacao or {},
        "input_hash": hash_canonico(entrada),
        "output_hash": hash_canonico(resultado),
        "ator_tipo": ator_tipo,
        "criado_em": _agora(),
    }


# ---------------------------------------------------------------------------
# Aprendizado institucional — anonimização e transições (KQ-009/KQ-010)
# ---------------------------------------------------------------------------
_PADROES_SENSIVEIS = [
    (re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"), "[CPF]"),
    (re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b"), "[CNPJ]"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "[EMAIL]"),
    (re.compile(r"(?<!\d)(?:\+?55\s?)?(?:\(?\d{2}\)?\s?)?9?\d{4}[-\s]?\d{4}(?!\d)"),
     "[TELEFONE]"),
    (re.compile(r"\bmatr[íi]cula\s*(?:n[ºo°.]?\s*)?\d+\b", re.IGNORECASE),
     "[MATRICULA]"),
]


def anonimizar_texto(texto: str) -> str:
    """Remove identificadores pessoais antes da curadoria (KQ-009)."""
    resultado = texto or ""
    for padrao, marcador in _PADROES_SENSIVEIS:
        resultado = padrao.sub(marcador, resultado)
    return resultado


def novo_feedback(processo_id: str | None, origem: str,
                  conteudo: dict) -> dict:
    """Feedback capturado — todo texto é anonimizado ANTES de gravar."""
    limpo = {
        chave: (anonimizar_texto(valor) if isinstance(valor, str)
                else valor)
        for chave, valor in (conteudo or {}).items()
    }
    return {
        "processo_id": processo_id,
        "origem": origem,
        "status": "CAPTURED",
        "conteudo": limpo,
        "evidencias": [],
    }


def transicao_feedback_valida(de: str, para: str) -> bool:
    return para in _TRANSICOES_FEEDBACK.get(de, set())


# ===========================================================================
# CENTRO DE GOVERNANÇA (pacote V6) — artefatos versionados do catálogo
# ===========================================================================
FLAG_CENTRO = "governance_center"
FLAG_CATALOGO = "clause_catalog_admin"
FLAG_POLITICAS_VISUAL = "visual_policy_builder"
FLAG_FAMILIAS_SHADOW = "model_family_resolution_shadow"
FLAG_FAMILIAS_ATIVA = "model_family_resolution_active"
FLAG_TEMPLATES = "template_builder"
FLAG_HERANCA = "tenant_inheritance_admin"
FLAG_IMPLANTACAO = "onboarding_assistant"
FLAG_PARECERES = "legal_opinion_ingestion"
FLAG_PARECERES_LOTE = "legal_opinion_batch_processing"
FLAG_LABORATORIO = "improvement_laboratory"
FLAG_PUBLICACAO_GATE = "governance_publication_gate"

# ===========================================================================
# PESQUISA DE PREÇOS (§40 do prompt do módulo)
#
# A constante mora aqui, e não como string solta no módulo, porque é
# assim que toda flag deste projeto é declarada — e porque uma string
# repetida em três arquivos é uma flag que um dia fica meio ligada.
#
# O valor é inglês em snake_case, como as demais. A Fase 3 nasceu com
# `pesquisa_precos` e desviava da convenção que a própria auditoria da
# Fase 0 tinha registrado; corrigido agora, antes de a interface e o
# banco de produção conhecerem o nome errado.
# ===========================================================================
FLAG_PESQUISA_PRECOS = "price_research"
FLAG_JEV_PRECOS = "jev_price_research"  # opt-in independente; ausente = OFF

# Cotações unificadas (Minhas Cotações → Elaborar Cotação, manual e
# automático no MESMO documento). Nasce DESLIGADA e depende da migração
# 0029 aplicada; desligada, o menu continua na tela da Pesquisa de Preços.
# Exige também `price_research` ligada: é a mesma entidade, outra tela.
FLAG_COTACOES_UNIFICADAS = "unified_quotations"

# Relatório de Cotação no padrão visual novo (pacote de 16/10/2026):
# compacto + Relatório Analítico Integral, da projeção única
# `relatorio_view`. Nasce DESLIGADA (sem linha em config_app = OFF);
# desligada, os botões continuam gerando o relatório Markdown anterior.
# Desligar não altera cesta, preço, emissão registrada nem PDF já emitido.
FLAG_RELATORIO_VISUAL = "precos_relatorio_visual"

# Teto da cotação automática (pacote de 17/10/2026): no máximo 15
# referências na cesta automática de cada item, repartidas entre as
# fontes (todas consultadas desde 21/10/2026), e só o necessário gravado.
# Política única em `estatistica.POLITICA_AUTOMATICA`, para a rota
# unificada e a legada.
# Nasce DESLIGADA; desligar volta ao comportamento anterior sem tocar em
# referência gravada ou decisão humana.
FLAG_TETO_AUTOMATICO = "cotacao_automatica_teto"

# Índice do PNCP por descrição (piloto de 10/11/2026, começando pelo Pará):
# com a flag ligada, a busca do item consulta também os resultados
# homologados indexados em `precos_pncp_resultados` (0042), coletados fora
# do clique por `scripts/indexar_pncp.py`. Nasce DESLIGADA; falha na
# leitura da flag NÃO liga a fonte. Desligar tira a fonte da próxima
# busca, sem tocar em referência gravada.
FLAG_PNCP_INDICE = "price_source_pncp_indice"

# Busca do índice do PNCP EM CAMADAS (0064, 14/12/2026): todos os termos
# primeiro, afrouxando até metade deles só se faltar linha. Com ~7,6 M
# linhas a busca antiga passava de 8 s em termos comuns e o item perdia a
# fonte (125 de 274 no lote de 12/12). Nasce DESLIGADA; flag ilegível =
# busca antiga. Desligar volta à `precos_pncp_buscar` na próxima consulta.
FLAG_BUSCA_INDICE_CAMADAS = "precos_busca_indice_camadas"

# Compras.gov com PRAZO por item na passada principal do lote (14/12/2026):
# a consulta ao vivo levou 52 de 61 s num item. Com a flag, o que não
# couber em `compras_gov.PRAZO_NO_LOTE_S` fica ADIADO e o mesmo lote o
# busca de novo, sem prazo, na rodada de recuperação. Nasce DESLIGADA;
# flag ilegível = sem prazo (comportamento anterior).
FLAG_COMPRAS_GOV_PRAZO_NO_LOTE = "precos_compras_gov_prazo_no_lote"

# Preço que ENTROU no índice do PNCP depois da última busca do item
# (15/12/2026, migração 0065): a pergunta "há novidade?" e a busca do item
# passam a olhar o que entrou desde então, não só o top N de relevância da
# base inteira. Default OFF; flag ilegível = comportamento de antes.
FLAG_BUSCA_INDICE_NOVOS = "precos_busca_indice_novos"

# Pacote de engenharia 2.0 (17/12/2026). As três nascem DESLIGADAS e
# flag ilegível = desligada; nenhuma é ligada por este pacote.
#   * paginada: a sonda de novidade lê as mudanças do índice em páginas
#     por cursor estável (migração 0066), em vez de uma página de 20;
#   * reabre: item com novidade DESCONHECIDA por cobertura incompleta
#     (página cheia sem continuação, orçamento esgotado) volta à fila. Sem
#     ela, só `sim` reabre — como antes; `desconhecido` fica registrado;
#   * sombra: o motor candidato (`precos.sombra`) roda ao lado do oficial
#     e só grava diagnóstico — nenhum efeito oficial.
FLAG_SONDA_PAGINADA = "precos_sonda_paginada"
FLAG_SONDA_DESCONHECIDO_REABRE = "precos_sonda_desconhecido_reabre"
FLAG_MOTOR_SOMBRA = "precos_motor_sombra"

# Vigília do lote (29/12/2026, `apps/api/govconect_api/vigilia.py`): o
# lote automático que termina com item pendente volta sozinho a ele por
# algumas horas, quando o índice do PNCP ganha preço pertinente. Nasce
# DESLIGADA; flag ilegível = desligada; desligar encerra a vigília no
# próximo aviso (o rollback).
FLAG_VIGILIA_LOTE = "precos_vigilia_lote"

# Alerta da camada de inteligência (`src/precos/inteligencia`, PR #280),
# 31/12/2026: depois da cesta final, `relevancia.veto` olha cada referência
# NA cesta e grava na trilha (`busca_concluida.inteligencia`) o que a fonte
# CONTRADIZ no item. Modo de OBSERVAÇÃO: não muda status, cesta, preço,
# relatório nem Jev — é sinal para medir e para a revisão do servidor, nunca
# filtro (na medida limpa, 1 em 10 referências boas ainda recebe alerta).
# Nasce DESLIGADA; flag ilegível = desligada.
FLAG_INTELIGENCIA_ALERTA = "precos_inteligencia_alerta"

# Cesta coerente (22/12/2026): a cesta automática reprovada no CV é refeita
# com a primeira combinação coerente NA MESMA ORDEM TÉCNICA — o preço só
# veta, não escolhe (`estatistica.recompor_coerente`). Nasce DESLIGADA;
# flag ilegível = desligada (cesta reprovada vai inteira para revisão).
FLAG_CESTA_COERENTE = "precos_cesta_coerente"

# Busca pela medida (22/12/2026): o índice do PNCP recebia "260MMX360MM"
# como palavra única e perdia "Nº 10" e "24/10" — trazia envelope de todo
# tamanho e a barreira de atributo recusava quase tudo. Com a flag, a fonte
# consulta também um grupo curto: o nome do item e a medida
# (`pncp_indice.grupo_da_medida`). Nasce DESLIGADA; flag ilegível =
# desligada (só os grupos de antes).
FLAG_BUSCA_POR_MEDIDA = "precos_busca_por_medida"

# Prova dos atributos essenciais (22/12/2026, `precos.prova`): na cotação
# automática, toda característica do nome do item precisa estar escrita na
# fonte, e pacotes de conteúdo diferente não se misturam. Nasce DESLIGADA;
# desligar é o rollback (volta a barreira por atributo de antes).
FLAG_ATRIBUTO_PROVADO = "precos_atributo_provado"

# Grupo do catálogo pelo nome comum (24/12/2026, `precos.nomes_do_catalogo`):
# "PAPEL SULFITE", "PASTA SUSPENSA" e "MARCADOR DE QUADRO BRANCO" caíam em
# grupo alheio do Compras.gov. Só muda ONDE se procura; as barreiras são as
# mesmas. Só vale com `precos_atributo_provado` também ligada. Nasce
# DESLIGADA; flag ilegível = desligada.
FLAG_GRUPO_POR_NOME = "precos_grupo_por_nome"

# PNCP nacional sob demanda (11/11/2026, `precos.pncp_nacional`): a busca
# textual do portal acha os pregões homologados do Brasil inteiro com a
# descrição do item, e a conferência de #187 lê o resultado. Com a flag
# ligada, SUBSTITUI o índice regional na resposta por `pncp` (o índice
# segue sendo coletado; desligar esta flag o devolve à busca). Nasce
# DESLIGADA; falha de leitura não liga a fonte.
FLAG_PNCP_NACIONAL = "price_source_pncp_nacional"

# Termos sugeridos por IA na busca de preços (cotação automática multiportal,
# 10/11/2026): só quando as variantes locais não bastaram, um pedido por
# item, com cache pela versão da descrição e da política (`expansao`). A IA
# devolve PALAVRAS; preço, equivalência e cesta seguem determinísticos.
# Nasce DESLIGADA; falha de leitura = sem IA.
FLAG_PRECOS_IA_TERMOS = "precos_ia_termos"

# Referência de custos de engenharia SINAPI (CAIXA/IBGE), em consulta
# PRÓPRIA — não é fonte da cesta de compras (Lei 14.133, art. 23, § 2º, I).
# Lê o índice da 0046, importado fora do clique por
# `python -m src.precos.sinapi_servico`. Nasce DESLIGADA; falha na leitura
# da flag não liga a consulta.
FLAG_REFERENCIA_SINAPI = "referencia_custos_sinapi"

# Referência de custos de engenharia da SEOP-PA (Planilha Padrão do Estado do
# Pará), em consulta PRÓPRIA como o SINAPI — não é fonte da cesta. Lê o
# índice da 0047, importado de PDF fora do clique e PUBLICADO só depois da
# aprovação de uma pessoa (`python -m src.precos.seop_servico aprovar`).
# Nasce DESLIGADA; falha na leitura da flag não liga a consulta.
FLAG_REFERENCIA_SEOP_PA = "referencia_custos_seop_pa"
# Remuneração da Tabela Unificada do SUS (SIGTAP/DATASUS), em consulta
# PRÓPRIA — não é preço de compra nem custo de obra, não entra na cesta.
# Lê o índice da 0048, importado fora do clique por
# `python -m src.precos.sigtap_servico`. Nasce DESLIGADA; falha na leitura
# da flag não liga a consulta.
FLAG_REFERENCIA_SIGTAP = "referencia_sus_sigtap"

# Referência de custos SICRO (DNIT), obras de infraestrutura de transportes,
# em consulta PRÓPRIA — mesmo fundamento do SINAPI, fora da cesta. Lê o
# índice da 0049, importado fora do clique por
# `python -m src.precos.sicro_servico`. Nasce DESLIGADA; falha na leitura
# da flag não liga a consulta.
FLAG_REFERENCIA_SICRO = "referencia_custos_sicro"

# Teto CMED de medicamentos (PF e PMVG por alíquota de ICMS), em consulta
# PRÓPRIA — preço máximo regulado, não preço de compra; o praticado segue
# sendo o do BPS. Lê o índice da 0050, importado fora do clique por
# `python -m src.precos.cmed_servico`. Nasce DESLIGADA; falha na leitura da
# flag não liga a consulta.
FLAG_REFERENCIA_CMED = "referencia_teto_cmed"

# Saneamento pré-cesta (pacote Jev de 17/10/2026): antes da cesta
# automática, cada item passa pela triagem de `precos.saneamento` —
# invalidação objetiva e suspeita estatística corroborada; o Jev entra
# com evidência, o motor decide. Retidas ficam gravadas, com motivo, e
# voltam à cesta por ato humano. Nasce DESLIGADA; desligar volta à
# seleção anterior sem tocar em referência gravada nem em cesta antiga.
FLAG_SANEAMENTO_PRE_CESTA = "precos_saneamento_pre_cesta"

# Ciência de alertas na emissão (mesmo pacote): preço atípico na cesta
# não trava o relatório — pede ciência num aviso, vinculada ao resultado
# e aos alertas, registrada na trilha e impressa no documento. Nasce
# DESLIGADA; desligada, vale o aviso de pendências anterior.
FLAG_CIENCIA_EMISSAO = "precos_ciencia_emissao"

# Verificação externa dos relatórios de preços (24/12/2026): código e QR em
# cada arquivo, registro com SHA-256 e consulta pública em `/verificar`
# (`precos.verificacao`). Nasce DESLIGADA e exige, ANTES de ligar, a migração
# 20261224010000 e, na API, `GOVCONECT_VERIFICACAO_KEY`: ligada sem elas, a
# emissão é recusada — nunca sai arquivo com código que não existe. Desligar
# volta ao relatório sem código; os já emitidos seguem verificáveis.
FLAG_RELATORIO_VERIFICACAO = "relatorio_verificacao"

# Consolidação dos Documentos de Formalização de Demanda. Nasce
# DESLIGADA: a etapa muda a ORIGEM da planilha orçamentária do processo,
# e ligar sem auditoria colocaria uma quantidade consolidada dentro de um
# edital antes de alguém conferir a conta.
FLAG_CONSOLIDACAO = "demand_consolidation"

# Correção dos documentos a partir de um parecer jurídico. Nasce
# DESLIGADA: ela ALTERA documentos já gerados e retira aprovações. Ligar
# sem auditoria deixaria um parecer mal interpretado reescrever cláusula
# de edital.
FLAG_CORRECAO_PARECER = "legal_opinion_correction"

FLAGS_V6 = (
    FLAG_CENTRO, FLAG_CATALOGO, FLAG_POLITICAS_VISUAL,
    FLAG_FAMILIAS_SHADOW, FLAG_FAMILIAS_ATIVA, FLAG_TEMPLATES,
    FLAG_HERANCA, FLAG_IMPLANTACAO, FLAG_PARECERES, FLAG_PARECERES_LOTE,
    FLAG_LABORATORIO, FLAG_PUBLICACAO_GATE,
)

TIPOS_ARTEFATO = ("clausula", "politica", "familia", "template")

COMPORTAMENTOS_CLAUSULA = ("FIXED_LOCKED", "FIXED_PARAMETERIZED",
                           "CONDITIONAL_LOCKED", "HYBRID", "AI_GENERATED")

# papéis do Centro (usuarios.papel_governanca; NULL = servidor comum)
PAPEIS_GOVERNANCA = ("proprietario", "admin_global", "admin_municipal",
                     "revisor_juridico", "publicador", "auditor")

ESTADOS_ARTEFATO = (
    "DRAFT", "UNDER_REVIEW", "APPROVED_FOR_SIMULATION", "SHADOW",
    "SCHEDULED", "PUBLISHED", "SUPERSEDED", "REVOKED",
)
_TRANSICOES_ARTEFATO = {
    "DRAFT": {"UNDER_REVIEW"},
    "UNDER_REVIEW": {"APPROVED_FOR_SIMULATION", "DRAFT"},
    "APPROVED_FOR_SIMULATION": {"SHADOW", "UNDER_REVIEW"},
    "SHADOW": {"SCHEDULED", "PUBLISHED", "UNDER_REVIEW"},
    "SCHEDULED": {"PUBLISHED", "UNDER_REVIEW"},
    "PUBLISHED": {"SUPERSEDED", "REVOKED"},
    "SUPERSEDED": set(),
    "REVOKED": set(),
}
ESTADOS_ARTEFATO_EDITAVEIS = ("DRAFT", "UNDER_REVIEW")


def transicao_artefato_valida(de: str, para: str) -> bool:
    return para in _TRANSICOES_ARTEFATO.get(de, set())


def versao_artefato_editavel(versao: dict) -> bool:
    """Publicada (ou além) é IMUTÁVEL — editar = derivar nova versão."""
    return versao.get("status") in ESTADOS_ARTEFATO_EDITAVEIS


def versao_publicada_vigente(versao: dict,
                             agora: datetime | None = None) -> bool:
    """True only for a PUBLISHED artifact effective at the UTC instant."""
    if not isinstance(versao, dict) or versao.get("status") != "PUBLISHED":
        return False
    agora = agora or datetime.now(timezone.utc)
    if agora.tzinfo is None or agora.utcoffset() is None:
        return False

    def parse(value):
        if value is None:
            return None
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed

    try:
        start = parse(versao.get("vigencia_inicio"))
        end = parse(versao.get("vigencia_fim"))
    except (TypeError, ValueError, OverflowError):
        return False
    return not ((start is not None and agora < start)
                or (end is not None and agora >= end))


# ---------------------------------------------------------------------------
# Validação de payload por tipo de artefato
# ---------------------------------------------------------------------------
def _validar_payload_clausula(payload: dict) -> list[str]:
    erros = []
    if not str(payload.get("titulo") or "").strip():
        erros.append("cláusula sem título")
    comportamento = payload.get("comportamento")
    if comportamento not in COMPORTAMENTOS_CLAUSULA:
        erros.append(f"comportamento inválido: {comportamento!r}")
    blocos_texto = payload.get("blocos")
    if not isinstance(blocos_texto, list) or not blocos_texto:
        erros.append("cláusula sem blocos de texto")
    if comportamento == "FIXED_PARAMETERIZED" and not payload.get(
            "parametros_permitidos"):
        erros.append("FIXED_PARAMETERIZED exige parametros_permitidos")
    for parametro in payload.get("parametros_obrigatorios") or []:
        if parametro not in (payload.get("parametros_permitidos") or []):
            erros.append(
                f"parâmetro obrigatório fora dos permitidos: {parametro}")
    return erros


def _validar_payload_politica(payload: dict) -> list[str]:
    erros = validar_condicao(payload.get("condicao") or {})
    acoes = payload.get("acoes")
    if not isinstance(acoes, list) or not acoes:
        erros.append("política sem ações")
    else:
        for i, acao in enumerate(acoes):
            if acao.get("type") not in TIPOS_ACAO:
                erros.append(f"ações[{i}]: tipo inválido {acao.get('type')!r}")
    if not isinstance(payload.get("prioridade", 100), int):
        erros.append("prioridade deve ser inteira")
    return erros


def _validar_payload_familia(payload: dict) -> list[str]:
    erros = []
    if not str(payload.get("nome") or "").strip():
        erros.append("família sem nome")
    if not payload.get("documentos_suportados"):
        erros.append("família sem documentos suportados")
    criterios = payload.get("criterios")
    if criterios:
        erros += validar_condicao(criterios)
    else:
        erros.append("família sem critérios de seleção")
    return erros


def _validar_payload_template(payload: dict) -> list[str]:
    erros = []
    supported = payload.get("documentos_suportados")
    if supported is not None:
        if (not isinstance(supported, list) or not supported or len(supported) > 16
                or len(set(item for item in supported if isinstance(item, str)))
                != len(supported)):
            erros.append("documentos_suportados deve ser lista única não vazia")
        elif any(re.fullmatch(r"[a-z][a-z0-9_]{0,31}", item) is None
                 for item in supported):
            erros.append("documentos_suportados contém tipo inválido")
    blocos_template = payload.get("blocos")
    if not isinstance(blocos_template, list) or not blocos_template:
        return ["template sem blocos"]
    tipos_validos = ("cabecalho", "titulo", "metadados",
                     "clausula_catalogo", "secao_gerada", "tabela",
                     "lista_itens", "matriz_riscos", "assinatura",
                     "anexo", "quebra", "rodape")
    ids = set()
    for i, bloco in enumerate(blocos_template):
        if bloco.get("tipo") not in tipos_validos:
            erros.append(f"blocos[{i}]: tipo inválido {bloco.get('tipo')!r}")
        bloco_id = bloco.get("id")
        if not bloco_id or bloco_id in ids:
            erros.append(f"blocos[{i}]: id ausente ou duplicado")
        ids.add(bloco_id)
        if bloco.get("tipo") == "clausula_catalogo" and \
                not bloco.get("clausula"):
            erros.append(f"blocos[{i}]: bloco de catálogo sem cláusula")
        if bloco.get("condicao"):
            erros += validar_condicao(bloco["condicao"],
                                      f"blocos[{i}].condicao")
    return erros


_VALIDADORES_PAYLOAD = {
    "clausula": _validar_payload_clausula,
    "politica": _validar_payload_politica,
    "familia": _validar_payload_familia,
    "template": _validar_payload_template,
}


def nova_versao_artefato(tipo_artefato: str, chave_estavel: str,
                         payload: dict, versao: int = 1,
                         status: str = "DRAFT",
                         vigencia_inicio: str | None = None,
                         vigencia_fim: str | None = None) -> dict:
    """Versão de artefato validada por tipo, com hash canônico."""
    if tipo_artefato not in TIPOS_ARTEFATO:
        raise ErroContrato(f"tipo de artefato inválido: {tipo_artefato!r}")
    if status not in ESTADOS_ARTEFATO:
        raise ErroContrato(f"status de artefato inválido: {status!r}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,}", chave_estavel or ""):
        raise ErroContrato(
            "chave_estavel inválida (minúsculas, dígitos, ., _, -)")
    if erros := _VALIDADORES_PAYLOAD[tipo_artefato](payload or {}):
        raise ErroContrato(
            f"{tipo_artefato} inválido(a): " + "; ".join(erros))
    return {
        "tipo_artefato": tipo_artefato,
        "chave_estavel": chave_estavel,
        "versao": versao,
        "status": status,
        "vigencia_inicio": vigencia_inicio,
        "vigencia_fim": vigencia_fim,
        "payload": payload,
        "hash": hash_canonico({"tipo": tipo_artefato,
                               "chave": chave_estavel,
                               "versao": versao, "payload": payload}),
    }


def derivar_versao_artefato(versao: dict) -> dict:
    """Nova versão DRAFT derivada (a publicada permanece intocada)."""
    return nova_versao_artefato(
        versao["tipo_artefato"], versao["chave_estavel"],
        versao["payload"], versao=int(versao.get("versao", 1)) + 1,
        status="DRAFT")


# ---------------------------------------------------------------------------
# Condição de política em linguagem de gente (Streamlit e API)
# ---------------------------------------------------------------------------
def descrever_condicao(condicao: dict) -> str:
    if "op" in condicao:
        juntor = {"ALL": " E ", "ANY": " OU ", "NOT": "NÃO "}[condicao["op"]]
        partes = [descrever_condicao(f)
                  for f in condicao.get("children", [])]
        if condicao["op"] == "NOT":
            return f"NÃO ({partes[0]})"
        return "(" + juntor.join(partes) + ")"
    return (f"{condicao.get('field')} {condicao.get('operator')} "
            f"{condicao.get('value', '')}")
