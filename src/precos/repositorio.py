"""
Persistência da pesquisa de preços (migração 0021).

Três decisões governam este módulo, e as três são consequência do que o
ensaio SQL mostrou, não preferência de estilo.

**1. Aqui não se usa a credencial de servidor.**

As tabelas da 0021 concedem a `authenticated` e a mais ninguém — igual a
`processos` e `geracoes` depois da 0019. `service_role` não tem grant
nenhum. Portanto o caminho é `db.cliente_do_usuario()`, com o JWT de
quem está operando, e é o RLS do banco que decide o que a pessoa
alcança.

Sem sessão do Supabase Auth, este módulo **recusa** — não cai para
`db._cliente()`. Cair seria transformar a matriz de políticas provada em
`tests/test_precos_fase3_rls.py` em decoração: uma política que nunca é
avaliada não protege nada, e o pior é que ela *parece* proteger. É a
mesma regra que a Etapa E fixou para o resto do app.

**2. Reexecutar não duplica.**

A garantia é do BANCO — índices únicos em (item, fonte, id externo), em
(pesquisa, chave de idempotência) e em (raiz, versão). Este módulo
apenas os usa direito: `upsert` com `on_conflict` onde repetir é normal,
e releitura da linha existente onde a chave já foi gasta. Idempotência
implementada só em Python seria idempotência até a primeira corrida
entre duas abas.

**3. Estado não anda sozinho.**

Toda mudança de estado passa por `estados.transitar_*` ANTES de ir ao
banco. O CHECK do SQL impede o valor inválido; a máquina de estados
impede a ORDEM inválida — que é o defeito de verdade, porque produz um
item `complete` que ninguém pesquisou.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .. import db, governanca
from . import estados
from .estados import EstadoItem, EstadoPesquisa
from .matching import Comparabilidade
from .modelo import Referencia

# Feature flag (§40). Ligada em nenhum lugar por esta fase: implementar
# não é ativar. O valor vem de `governanca.py`, onde moram todas as
# flags do projeto — string repetida em três arquivos é flag que um dia
# fica meio ligada.
FLAG = governanca.FLAG_PESQUISA_PRECOS

TABELA_PESQUISAS = "pesquisas_preco"
TABELA_ITENS = "pesquisa_preco_itens"
TABELA_REFERENCIAS = "pesquisa_preco_referencias"
TABELA_EVENTOS = "pesquisa_preco_eventos"

# Colunas que o `upsert` de referência atualiza quando a linha já existe.
# `bruto`, `raw_hash` e `coletado_em` FICAM como estavam: são a evidência
# do que a fonte devolveu na coleta, e reescrevê-las apagaria a prova que
# o §34 manda guardar.
_CONFLITO_REFERENCIA = "item_id,fonte_id,id_externo"

# Cabeçalho editável sem criar revisão. `processo_id` está aqui porque o
# §17-B prevê a pesquisa autônoma sendo vinculada a um processo depois.
# `valor_global` NÃO está: é derivado dos itens, e digitá-lo à mão faria
# o total divergir da soma que o sustenta.
CAMPOS_EDITAVEIS = frozenset({
    "nome", "objeto", "responsavel", "local_referencia", "data_base",
    "processo_id",
    # A quem o relatório se destina (0041): dá o timbrado, não o valor.
    "destinatario_secretaria_id", "destinatario_externo",
})


class SemSessao(db.ErroBanco):
    """
    Não há JWT de usuário — e o módulo não opera sem ele.

    Erro específico (e não `ErroBanco` genérico) porque a interface
    precisa saber a diferença entre "o banco falhou" e "você não está
    autenticado pelo Supabase Auth": a primeira é um incidente, a
    segunda é uma tela de login.
    """


class ConflitoDeVersao(db.ErroBanco):
    """
    Outra aba (ou outra pessoa) mudou o item depois que esta tela o leu.

    Nada foi sobrescrito: quem recebe o erro recarrega o item do banco e
    reaplica a própria mudança sobre a versão atual (pacote, U07).
    """


def modulo_ativo() -> bool:
    """Feature flag do módulo. Default OFF, como manda o §40."""
    return db.flag_ativa(FLAG)


def _cliente():
    """
    Cliente com o JWT do usuário. Sem sessão, recusa.

    Não existe caminho alternativo aqui de propósito — ver o cabeçalho
    do módulo.
    """
    cliente = db.cliente_do_usuario()
    if cliente is None:
        raise SemSessao(
            "A pesquisa de preços exige sessão autenticada. Entre no "
            "sistema para continuar.")
    return cliente


# ---------------------------------------------------------------------------
# Serialização
#
# `Decimal` vira TEXTO, nunca `float`. O PostgREST envia JSON, e
# `json.dumps(float(Decimal('0.1')))` reintroduz o erro binário que o
# módulo inteiro existe para evitar. O Postgres converte o texto para
# `numeric` sem perda.
# ---------------------------------------------------------------------------
def _numero(valor: Decimal | int | float | None) -> str | None:
    if valor is None:
        return None
    return format(Decimal(str(valor)), "f")


def _data(valor: date | str | None) -> str | None:
    if valor is None or valor == "":
        return None
    return valor.isoformat() if isinstance(valor, date) else str(valor)


def linha_de_referencia(referencia: Referencia,
                        comparabilidade: Comparabilidade | None = None,
                        *, tenant_id: str, item_id: str) -> dict:
    """
    Uma referência do domínio virando linha da tabela.

    Guarda os três níveis que o §34 e o §35 pedem juntos: o que a fonte
    disse, o que o motor derivou com prova, e o payload bruto com o
    hash. Sem os três, a pesquisa não se refaz meses depois.
    """
    linha: dict[str, Any] = {
        "item_id": item_id,
        "tenant_id": tenant_id,
        "fonte_id": referencia.fonte.id,
        "fonte_nome": referencia.fonte.nome,
        "fonte_tipo": referencia.fonte.tipo,
        "id_externo": referencia.id_externo,
        "referencia_externa": referencia.referencia_externa,
        "raw_hash": referencia.raw_hash,
        "descricao_original": referencia.descricao_original,
        "unidade_original": referencia.unidade_original,
        "quantidade_original": _numero(referencia.quantidade_original),
        "valor_unitario_original": _numero(
            referencia.valor_unitario_original),
        "capacidade_embalagem": _numero(referencia.capacidade_embalagem),
        "unidade_normalizada": referencia.unidade_normalizada,
        "valor_unitario_normalizado": _numero(
            referencia.valor_unitario_normalizado),
        # A natureza é PERSISTIDA, não recalculada na leitura: ela
        # depende de qual campo da fonte trouxe o número, e esse campo
        # só existe no instante da coleta. Sem gravá-la, a proteção
        # contra valor estimado de terceiro se perderia na primeira
        # releitura da pesquisa.
        "natureza_valor": referencia.natureza_valor.value,
        "codigo_catalogo": referencia.codigo_catalogo,
        "tipo_catalogo": referencia.tipo_catalogo,
        "orgao": referencia.orgao,
        "uf": referencia.uf,
        "municipio": referencia.municipio,
        "fornecedor": referencia.fornecedor,
        "ni_fornecedor": referencia.ni_fornecedor,
        "marca": referencia.marca,
        "data_compra": _data(referencia.data_compra),
        "data_resultado": _data(referencia.data_resultado),
        "status": referencia.status.value,
        "motivos": list(referencia.motivos),
        "bruto": referencia.bruto,
    }
    if comparabilidade is not None:
        relatorio = comparabilidade.para_relatorio()
        linha.update({
            "score": relatorio["score"],
            "identidade": relatorio["identidade"],
            "circunstancias": relatorio["circunstancias"],
            "fatores": relatorio["fatores"],
        })
    return linha


# ---------------------------------------------------------------------------
# Pesquisa
# ---------------------------------------------------------------------------
def criar_pesquisa(nome: str, *, auth_user_id: str,
                   secretaria_id: str | None = None,
                   processo_id: str | None = None,
                   objeto: str = "", responsavel: str = "",
                   local_referencia: str = "",
                   data_base: date | str | None = None,
                   perfil_normativo: str = "lei_14133",
                   filtros: dict | None = None,
                   versao_algoritmo: str = "", versao_regras: str = "",
                   idempotency_key: str = "",
                   destinatario_secretaria_id: str | None = None,
                   destinatario_externo: str = "") -> dict:
    """
    Cria a pesquisa em RASCUNHO e devolve a linha.

    O destinatário (0041) só vai no corpo quando informado: sem ele, a
    criação continua valendo num banco em que a 0041 ainda não entrou.

    Com `idempotency_key`, reexecutar devolve a pesquisa que já existe
    em vez de criar a segunda — inclusive na corrida entre duas abas,
    resolvida pelo índice único do banco e não por esta função.
    """
    if idempotency_key:
        existente = obter_por_chave(idempotency_key)
        if existente:
            return existente

    registro = {
        "tenant_id": db.tenant_atual(),
        "auth_user_id": auth_user_id,
        "secretaria_id": secretaria_id,
        "processo_id": processo_id,
        "nome": nome,
        "objeto": objeto,
        "responsavel": responsavel,
        "local_referencia": local_referencia,
        "data_base": _data(data_base),
        "perfil_normativo": perfil_normativo,
        "estado": EstadoPesquisa.RASCUNHO.value,
        "filtros": filtros or {},
        "versao_algoritmo": versao_algoritmo,
        "versao_regras": versao_regras,
        "idempotency_key": idempotency_key,
    }
    if destinatario_secretaria_id:
        registro["destinatario_secretaria_id"] = destinatario_secretaria_id
    if destinatario_externo:
        registro["destinatario_externo"] = destinatario_externo
    try:
        resposta = _cliente().table(TABELA_PESQUISAS).insert(
            registro).execute()
        return resposta.data[0]
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        # A corrida perdida cai aqui: a outra aba gravou primeiro e o
        # índice único recusou. Devolver a linha dela é o comportamento
        # idempotente correto.
        texto = str(exc).lower()
        if idempotency_key and ("duplicate" in texto or "unique" in texto):
            existente = obter_por_chave(idempotency_key)
            if existente:
                return existente
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def obter_por_chave(idempotency_key: str) -> dict | None:
    if not idempotency_key:
        return None
    try:
        resposta = (
            _cliente().table(TABELA_PESQUISAS).select("*")
            .eq("idempotency_key", idempotency_key).limit(1).execute())
        return resposta.data[0] if resposta.data else None
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def obter_pesquisa(pesquisa_id: str) -> dict | None:
    try:
        resposta = (
            _cliente().table(TABELA_PESQUISAS).select("*")
            .eq("id", pesquisa_id).limit(1).execute())
        return resposta.data[0] if resposta.data else None
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def listar_pesquisas(limite: int = 20,
                     processo_id: str | None = None) -> list[dict]:
    """
    Pesquisas mais recentes que o usuário alcança.

    Sem filtro de tenant nesta consulta, e é proposital: o filtro é do
    RLS. Repeti-lo aqui daria a impressão de que a segurança está no
    aplicativo — e faria a política deixar de ser exercitada.
    """
    try:
        consulta = (
            _cliente().table(TABELA_PESQUISAS)
            .select("id, nome, objeto, estado, versao, raiz_id, "
                    "valor_global, processo_id, atualizado_em, criado_em, "
                    "responsavel, perfil_normativo, auth_user_id"))
        if processo_id:
            consulta = consulta.eq("processo_id", processo_id)
        resposta = (consulta.order("atualizado_em", desc=True)
                    .limit(limite).execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def mover_pesquisa(pesquisa_id: str, destino: EstadoPesquisa,
                   atual: EstadoPesquisa | str | None = None) -> dict:
    """
    Muda o estado da pesquisa, validando a transição ANTES de gravar.

    `atual` pode ser passado por quem já tem a linha em mãos; sem ele, a
    função lê. Ler é o caminho seguro — o estado pode ter mudado em
    outra aba —, e por isso é o padrão.
    """
    if atual is None:
        linha = obter_pesquisa(pesquisa_id)
        if not linha:
            raise db.ErroBanco("Pesquisa de preços não encontrada.")
        atual = linha["estado"]
    origem = EstadoPesquisa(atual)
    estados.transitar_pesquisa(origem, destino)   # levanta se não valer

    campos: dict[str, Any] = {"estado": destino.value}
    if destino is EstadoPesquisa.APLICADA:
        # Timestamp em ISO, não a string 'now()': o corpo vai como JSON
        # e o Postgres tentaria converter o literal 'now()' para
        # timestamptz — o que falha.
        campos["aplicada_em"] = datetime.now(timezone.utc).isoformat()
    try:
        resposta = (_cliente().table(TABELA_PESQUISAS)
                    .update(campos).eq("id", pesquisa_id).execute())
        if not resposta.data:
            # RLS de UPDATE filtra em silêncio: zero linhas significa
            # "você não escreve nesta pesquisa", não "sumiu".
            raise db.ErroBanco(
                "Não foi possível alterar esta pesquisa de preços.")
        return resposta.data[0]
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def atualizar_pesquisa(pesquisa_id: str, **campos) -> dict:
    """
    Campos do cabeçalho que NÃO versionam (nome, objeto, responsável…).

    A regra é uma LISTA DE PERMITIDOS, não de proibidos. Com lista de
    proibidos, `estado` passava — e escrever `estado` por aqui pularia a
    máquina de estados inteira, que é justamente o que ela existe para
    impedir. Lista de permitidos também não envelhece: coluna nova nasce
    fechada em vez de nascer aberta.

    Cada recusa aponta o caminho certo em vez de só negar: `estado` vai
    por `mover_pesquisa`, o que muda o resultado vai por `revisar` (§44).
    Corrigir a grafia do nome não é revisão da pesquisa; trocar o método
    é, porque muda o valor que vai para o processo.
    """
    if estados.exige_nova_revisao(campos):
        proibidos = sorted(estados.CAMPOS_QUE_VERSIONAM & set(campos))
        raise ValueError(
            f"{', '.join(proibidos)}: alterar isto cria revisão nova — "
            "use `revisar()`, que preserva o histórico")
    if "estado" in campos:
        raise ValueError(
            "estado: use `mover_pesquisa()`, que valida a transição — "
            "escrever o estado direto pula a máquina de estados")
    fora = sorted(set(campos) - CAMPOS_EDITAVEIS)
    if fora:
        raise ValueError(
            f"{', '.join(fora)}: não é campo editável do cabeçalho "
            f"(editáveis: {', '.join(sorted(CAMPOS_EDITAVEIS))})")
    if "data_base" in campos:
        campos["data_base"] = _data(campos["data_base"])
    try:
        resposta = (_cliente().table(TABELA_PESQUISAS)
                    .update(campos).eq("id", pesquisa_id).execute())
        if not resposta.data:
            raise db.ErroBanco(
                "Não foi possível alterar esta pesquisa de preços.")
        return resposta.data[0]
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def revisar(pesquisa_id: str, motivo: str = "") -> str:
    """
    Cria a revisão lógica (§44) e devolve o id da nova pesquisa.

    O trabalho é da RPC `revisar_pesquisa_preco`: copiar cabeçalho,
    itens e referências dentro do banco, numa transação só. Uma pesquisa
    de 210 itens tem ~6.300 referências — trazê-las para o Python e
    reescrevê-las seria lento e, pior, não atômico.
    """
    try:
        resposta = _cliente().rpc(
            "revisar_pesquisa_preco",
            {"p_pesquisa": pesquisa_id, "p_motivo": motivo}).execute()
        return resposta.data
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


# Consultas SIMULTÂNEAS ao índice do PNCP no processo (28/11/2026). A RPC
# custa 1,6 s em média e até 8 s (pg_stat_statements, 2.830 chamadas): é
# busca textual com OR de até 24 termos sobre 957 mil linhas. Com o lote em
# paralelo, sem teto, N itens seriam N consultas pesadas ao mesmo tempo no
# banco que atende todos os usuários. Vale também para a conferência de
# novidades na largada do lote.
# 29/11/2026: com a 0057 (busca na tabela enxuta) a RPC caiu para 435 ms de
# média a frio e 1,5 s no pior caso (P95 1,2 s; 546 ms com o importador
# rodando), medidos em produção como `authenticated`. O teto de 2 virou o
# gargalo do lote (paralelo 4): passa a acompanhar o paralelo do lote.
INDICE_PNCP_SIMULTANEAS = 4
_VAGAS_INDICE_PNCP = __import__("threading").BoundedSemaphore(INDICE_PNCP_SIMULTANEAS)


def rpc_da_busca_do_indice() -> str:
    """
    Qual RPC do índice chamar: a busca em camadas (0064) só com a flag
    LIDA e ligada. Flag que não pôde ser lida fica na busca antiga — a
    função nova nunca liga por acidente.
    """
    try:
        ligada = db.flag_ativa(governanca.FLAG_BUSCA_INDICE_CAMADAS)
    except Exception:  # noqa: BLE001 — leitura de flag nunca liga a novidade
        ligada = False
    return "precos_pncp_buscar_camadas" if ligada else "precos_pncp_buscar"


def buscar_indice_pncp(termos: list[str], *, uf: str | None = None,
                       desde=None, ate=None, limite: int = 50) -> list[dict]:
    """
    Resultados homologados do PNCP no índice (0042), por termos da
    descrição. Lê com o JWT do usuário, pela RPC `precos_pncp_buscar` —
    nenhuma chamada externa. Erro sobe: quem decide que índice fora não
    derruba a busca é a fonte (`pncp_indice.PNCPIndice`).
    """
    with _VAGAS_INDICE_PNCP:
        resposta = _cliente().rpc(rpc_da_busca_do_indice(), {
            "p_termos": [str(t) for t in termos],
            "p_uf": (uf or None) and str(uf).upper(),
            "p_desde": desde.isoformat() if desde else None,
            "p_ate": ate.isoformat() if ate else None,
            "p_limite": int(limite)}).execute()
    return resposta.data


def resultados_do_indice_pncp(ids: list[str]) -> list[dict]:
    """
    As linhas VIGENTES do índice com estas chaves, com o `bruto` inteiro — o
    mesmo contrato de linha de `buscar_indice_pncp`. O cabeçalho da
    contratação mora à parte desde a 0061 e é juntado aqui, em duas leituras
    por chave primária. Linha cujo cabeçalho não veio fica de fora. Erro sobe.
    """
    saida: list[dict] = []
    for inicio in range(0, len(ids), 50):
        linhas = (_cliente().table("precos_pncp_resultados")
                  .select("id_externo,bruto,cabecalho_hash,versao_coletor,"
                          "coletado_em,plataforma,hash_linha,vigente")
                  .in_("id_externo", list(ids[inicio:inicio + 50]))
                  .eq("vigente", True).execute()).data or []
        hashes = sorted({str(l["cabecalho_hash"]) for l in linhas
                         if l.get("cabecalho_hash")})
        cabecalhos = {}
        if hashes:
            cabecalhos = {c["hash"]: c["cabecalho"] for c in (
                _cliente().table("precos_cabecalhos_pncp")
                .select("hash,cabecalho").in_("hash", hashes)
                .execute()).data or []}
        for linha in linhas:
            guardado = linha.pop("cabecalho_hash", None)
            if guardado:
                if guardado not in cabecalhos:
                    continue
                linha["bruto"] = {**(linha.get("bruto") or {}),
                                  "contratacao": cabecalhos[guardado]}
            saida.append(linha)
    return saida


def busca_dos_novos_ligada() -> bool:
    """A busca do que entrou depois (0065) só com a flag LIDA e ligada."""
    try:
        return bool(db.flag_ativa(governanca.FLAG_BUSCA_INDICE_NOVOS))
    except Exception:  # noqa: BLE001 — leitura de flag nunca liga a novidade
        return False


def flag_lida(nome: str) -> bool:
    """Flag de comportamento novo: ilegível = desligada."""
    try:
        return bool(db.flag_ativa(nome))
    except Exception:  # noqa: BLE001
        return False


def mudancas_do_indice_pncp(termos: list[str], *, visivel_desde, apos=None,
                            uf: str | None = None, desde=None, ate=None,
                            limite: int = 50) -> dict:
    """
    Uma página das mudanças do índice do PNCP depois de `visivel_desde`,
    em ordem estável (visivel_em, id_externo), a partir do cursor `apos`
    (0066). Devolve `{"linhas", "continua", "cursor"}`. Erro sobe — quem
    transforma falha em `desconhecido` é a sonda.
    """
    apos_visivel, apos_id = (apos or (None, None))
    with _VAGAS_INDICE_PNCP:
        resposta = _cliente().rpc("precos_pncp_mudancas_pagina", {
            "p_termos": [str(t) for t in termos],
            "p_visivel_desde": visivel_desde.isoformat(),
            "p_apos_visivel": apos_visivel,
            "p_apos_id": apos_id,
            "p_uf": (uf or None) and str(uf).upper(),
            "p_desde": desde.isoformat() if desde else None,
            "p_ate": ate.isoformat() if ate else None,
            "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_indice_pncp_novos(termos: list[str], *, visivel_desde, uf: str | None = None,
                             desde=None, ate=None, limite: int = 50) -> list[dict]:
    """
    As linhas do índice do PNCP que ficaram visíveis DEPOIS de
    `visivel_desde` (0065) e casam com pelo menos metade dos termos — o
    filtro de instante vem antes do ranking e do limite. Mesmo contrato de
    linha de `buscar_indice_pncp`. Erro sobe.
    """
    with _VAGAS_INDICE_PNCP:
        resposta = _cliente().rpc("precos_pncp_buscar_novos", {
            "p_termos": [str(t) for t in termos],
            "p_visivel_desde": visivel_desde.isoformat(),
            "p_uf": (uf or None) and str(uf).upper(),
            "p_desde": desde.isoformat() if desde else None,
            "p_ate": ate.isoformat() if ate else None,
            "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_indice_bps(termos: list[str], *, catmat: str | None = None,
                      uf: str | None = None, desde=None, ate=None,
                      limite: int = 50) -> list[dict]:
    """
    Preços pagos do BPS no índice (0044), por CATMAT ou por termos. Lê com
    o JWT do usuário, pela RPC `precos_bps_buscar` — nenhuma chamada
    externa. Erro sobe: quem decide que índice fora não derruba a busca é
    a fonte (`bps.BPSIndice`).
    """
    resposta = _cliente().rpc("precos_bps_buscar", {
        "p_termos": [str(t) for t in termos],
        "p_catmat": str(catmat) if catmat else None,
        "p_uf": (uf or None) and str(uf).upper(),
        "p_desde": desde.isoformat() if desde else None,
        "p_ate": ate.isoformat() if ate else None,
        "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_sinapi(termos: list[str], *, codigo: str | None = None,
                  uf: str | None = None, competencia: str | None = None,
                  regime: str | None = None, tipo: str | None = None,
                  limite: int = 50) -> list[dict]:
    """
    Custos referenciais do SINAPI no índice (0046), por código ou termos.
    Lê com o JWT do usuário, pela RPC `precos_sinapi_buscar` — nenhuma
    chamada externa. Erro sobe: quem o traduz é `sinapi.ConsultaSINAPI`.
    """
    resposta = _cliente().rpc("precos_sinapi_buscar", {
        "p_termos": [str(t) for t in termos],
        "p_codigo": str(codigo) if codigo else None,
        "p_uf": (uf or None) and str(uf).upper(),
        "p_competencia": competencia or None,
        "p_regime": regime or None, "p_tipo": tipo or None,
        "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_seop(termos: list[str], *, codigo: str | None = None,
                competencia: str | None = None, limite: int = 50) -> list[dict]:
    """
    Custos de referência da SEOP-PA no índice (0047), por código ou termos.
    Lê com o JWT do usuário, pela RPC `precos_seop_buscar` — nenhuma chamada
    externa; só o que foi aprovado e publicado é vigente.
    """
    resposta = _cliente().rpc("precos_seop_buscar", {
        "p_termos": [str(t) for t in termos],
        "p_codigo": str(codigo) if codigo else None,
        "p_competencia": competencia or None,
        "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_sigtap(termos: list[str], *, codigo: str | None = None,
                  competencia: str | None = None, modalidade: str | None = None,
                  limite: int = 50) -> list[dict]:
    """
    Remuneração da Tabela Unificada do SUS no índice (0048), por código ou
    termos. Lê com o JWT do usuário, pela RPC `precos_sigtap_buscar` —
    nenhuma chamada externa. Erro sobe: quem o traduz é a rota.
    """
    resposta = _cliente().rpc("precos_sigtap_buscar", {
        "p_termos": [str(t) for t in termos],
        "p_codigo": str(codigo) if codigo else None,
        "p_competencia": competencia or None,
        "p_modalidade": modalidade or None,
        "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_sicro(termos: list[str], *, codigo: str | None = None,
                 uf: str | None = None, competencia: str | None = None,
                 regime: str | None = None, tipo: str | None = None,
                 limite: int = 50) -> list[dict]:
    """
    Custos referenciais do SICRO no índice (0049), por código ou termos.
    Lê com o JWT do usuário, pela RPC `precos_sicro_buscar` — nenhuma
    chamada externa. Erro sobe: quem o traduz é a rota.
    """
    resposta = _cliente().rpc("precos_sicro_buscar", {
        "p_termos": [str(t) for t in termos],
        "p_codigo": str(codigo).upper() if codigo else None,
        "p_uf": (uf or None) and str(uf).upper(),
        "p_competencia": competencia or None,
        "p_regime": regime or None, "p_tipo": tipo or None,
        "p_limite": int(limite)}).execute()
    return resposta.data


def buscar_cmed(termos: list[str], *, codigo: str | None = None,
                limite: int = 50) -> list[dict]:
    """
    Teto CMED da lista vigente (0050), por código (GGREM, registro ou EAN)
    ou termos. Lê com o JWT do usuário, pela RPC `precos_cmed_buscar` —
    nenhuma chamada externa. Erro sobe: quem o traduz é a rota.
    """
    resposta = _cliente().rpc("precos_cmed_buscar", {
        "p_termos": [str(t) for t in termos],
        "p_codigo": str(codigo) if codigo else None,
        "p_limite": int(limite)}).execute()
    return resposta.data


def historico(pesquisa_id: str) -> list[dict]:
    """
    Todas as revisões da mesma pesquisa lógica, da primeira à vigente.

    `raiz_id` é nulo na primeira revisão, então a chave da linhagem é
    `coalesce(raiz_id, id)`. Como o PostgREST não expressa `coalesce`
    num filtro, a raiz é resolvida em duas consultas — que é o preço de
    não guardar a raiz repetida em cada linha.
    """
    linha = obter_pesquisa(pesquisa_id)
    if not linha:
        return []
    raiz = linha.get("raiz_id") or linha["id"]
    try:
        resposta = (
            _cliente().table(TABELA_PESQUISAS)
            .select("id, versao, estado, motivo_da_revisao, valor_global, "
                    "criado_em, revisao_de")
            .or_(f"id.eq.{raiz},raiz_id.eq.{raiz}")
            .order("versao").execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


# ---------------------------------------------------------------------------
# Itens
# ---------------------------------------------------------------------------
def salvar_itens(pesquisa_id: str, itens: list[dict]) -> list[dict]:
    """
    Grava os itens da pesquisa. Reexecutar com os mesmos números
    ATUALIZA em vez de duplicar — a chave é (pesquisa, número).

    É o que torna a importação da planilha repetível: importar duas
    vezes a mesma planilha de 210 itens deixa 210 itens, não 420.
    """
    if not itens:
        return []
    tenant = db.tenant_atual()
    registros = []
    # PostgREST exige as MESMAS chaves em todos os objetos de um lote.
    extras = [c for c in ("lote", "uf") if any(i.get(c) for i in itens)]
    com_estado = any(i.get("estado") for i in itens)
    for posicao, item in enumerate(itens, start=1):
        registro = {
            "pesquisa_id": pesquisa_id,
            "tenant_id": tenant,
            "numero": int(item.get("numero") or posicao),
            "codigo": item.get("codigo") or None,
            "tipo_catalogo": item.get("tipo_catalogo") or None,
            "descricao": item.get("descricao") or "",
            "unidade": item.get("unidade") or "",
            "quantidade": _numero(item.get("quantidade")),
        }
        # O estado só vai quando quem chama o declara. Mandá-lo sempre
        # ("pending" por padrão) fazia a reimportação de uma planilha
        # devolver a PENDENTE itens já pesquisados, por fora da máquina de
        # estados. Item novo nasce `pending` pelo DEFAULT da coluna.
        if com_estado:
            registro["estado"] = EstadoItem(
                item.get("estado") or EstadoItem.PENDENTE).value
        # Colunas da migração 0029 — só quando o lote as traz, para que
        # um banco ainda sem a 0029 continue aceitando a gravação.
        for coluna in extras:
            registro[coluna] = str(item[coluna]) if item.get(coluna) else None
        registros.append(registro)
    try:
        resposta = (_cliente().table(TABELA_ITENS)
                    .upsert(registros, on_conflict="pesquisa_id,numero")
                    .execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def listar_itens(pesquisa_id: str) -> list[dict]:
    try:
        resposta = (_cliente().table(TABELA_ITENS).select("*")
                    .eq("pesquisa_id", pesquisa_id).order("numero").execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


CAMPOS_DO_ITEM = frozenset({"codigo", "tipo_catalogo", "descricao", "unidade",
                            "quantidade", "lote", "uf", "removido_em",
                            "numero"})


def atualizar_item(item_id: str, campos: dict,
                   revisao_esperada: int | None = None) -> dict:
    """
    Campos DESCRITIVOS do item (lista de permitidos). Estado vai por
    `mover_item`; preço, por `atualizar_estimativa`. `lote`, `uf` e
    `removido_em` são da 0029.
    """
    fora = sorted(set(campos) - CAMPOS_DO_ITEM)
    if fora:
        raise ValueError(f"{', '.join(fora)}: não é campo descritivo do item")
    campos = dict(campos)
    if "quantidade" in campos:
        campos["quantidade"] = _numero(campos["quantidade"])
    try:
        return _update_item(item_id, campos, revisao_esperada)
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def itens_de_varias(pesquisa_ids: list[str]) -> list[dict]:
    """
    Itens de várias pesquisas numa consulta só — o resumo de "Minhas
    Cotações" (itens, 3+ considerados, pendências) não pode custar uma
    consulta por linha da lista.
    """
    if not pesquisa_ids:
        return []
    try:
        resposta = (_cliente().table(TABELA_ITENS)
                    .select("id, pesquisa_id, numero, estado, estatisticas, "
                            "preco_total, removido_em")
                    .in_("pesquisa_id", list(pesquisa_ids)).execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        texto = str(exc).lower()
        if "removido_em" in texto:
            # banco ainda sem a 0029: a lista funciona sem a coluna
            resposta = (_cliente().table(TABELA_ITENS)
                        .select("id, pesquisa_id, numero, estado, "
                                "estatisticas, preco_total")
                        .in_("pesquisa_id", list(pesquisa_ids)).execute())
            return resposta.data or []
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def definir_catalogo(item: dict, codigo: str, tipo: str = "CATMAT") -> dict:
    """
    Grava o CATMAT/CATSER ESCOLHIDO PELO SERVIDOR e devolve o item à fila.

    A escolha é humana (ver `precos.catalogo`): o sistema sugere, nunca
    grava sozinho. Item já pesquisado volta a BUSCANDO — a mesma porta do
    "Buscar mais" — para a próxima rodada consultar o código novo.
    """
    codigo = str(codigo or "").strip()
    tipo = str(tipo or "").upper()
    if not codigo.isdigit() or tipo not in ("CATMAT", "CATSER"):
        raise db.ErroBanco("Informe um código CATMAT/CATSER numérico.")
    atual = EstadoItem(item.get("estado") or EstadoItem.PENDENTE)
    campos = {"codigo": codigo, "tipo_catalogo": tipo, "erro": None}
    if atual in (EstadoItem.PENDENTE, EstadoItem.BUSCANDO):
        try:
            resposta = (_cliente().table(TABELA_ITENS)
                        .update(campos).eq("id", str(item["id"])).execute())
            if not resposta.data:
                raise db.ErroBanco("Não foi possível alterar este item.")
            return resposta.data[0]
        except db.ErroBanco:
            raise
        except Exception as exc:  # noqa: BLE001
            raise db._traduzir_erro(exc) from exc  # noqa: SLF001
    return mover_item(str(item["id"]), EstadoItem.BUSCANDO, atual, **campos)


def mover_item(item_id: str, destino: EstadoItem,
               atual: EstadoItem | str, **campos) -> dict:
    """
    Muda o estado do item — validando a transição — e, no mesmo write,
    grava o que aquele estado produziu.

    Uma chamada só, de propósito: gravar o preço e mudar o estado em
    dois writes deixa uma janela em que o item está `complete` sem
    preço, e é essa a linha que a tela de resumo lê.
    """
    estados.transitar_item(EstadoItem(atual), destino)
    campos["estado"] = destino.value
    for chave in ("preco_estimado", "preco_total", "quantidade"):
        if chave in campos:
            campos[chave] = _numero(campos[chave])
    try:
        resposta = (_cliente().table(TABELA_ITENS)
                    .update(campos).eq("id", item_id).execute())
        if not resposta.data:
            raise db.ErroBanco("Não foi possível alterar este item.")
        return resposta.data[0]
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def estatisticas_com_decisoes(estimativa, decisoes: dict | None) -> dict:
    """
    A memória estatística da estimativa + as DECISÕES humanas do item
    (método escolhido, exceção à regra dos três). As decisões não são
    produto do cálculo — são entrada dele — e sobrevivem a cada recálculo
    em vez de sumir na próxima regravação de `estatisticas`.
    """
    gravado = estimativa.para_relatorio()
    if decisoes:
        gravado["decisoes"] = decisoes
    return gravado


def registrar_estimativa(item_id: str, estimativa, *,
                         atual: EstadoItem | str,
                         quantidade: Decimal | None = None,
                         decisoes: dict | None = None) -> dict:
    """
    Grava o resultado de `estatistica.estimar` e manda o item para
    REVISÃO — não para concluído.

    A distinção não é burocracia. O motor terminou de calcular; quem
    conclui é a pessoa que olha a cesta, os discrepantes e a memória de
    cálculo (§20). Um item que passasse de `matching` direto a
    `complete` produziria pesquisa "concluída" que ninguém leu, e é
    exatamente o que a máquina de estados recusa.

    A `Estimativa` decide entre REVISÃO e INCOMPLETO, não quem chama:
    deixar o chamador escolher permitiria mandar para revisão um item
    cuja cesta não fechou a regra dos três, como se houvesse o que
    aprovar.
    """
    destino = (EstadoItem.EM_REVISAO if estimativa.concluida
               else EstadoItem.INCOMPLETO)
    return mover_item(
        item_id, destino, atual,
        metodo=estimativa.metodo,
        preco_estimado=estimativa.valor_unitario,
        preco_total=estimativa.valor_total(quantidade),
        estatisticas=estatisticas_com_decisoes(estimativa, decisoes),
        justificativa="\n".join(estimativa.memoria))


def _update_item(item_id: str, campos: dict,
                 revisao_esperada: int | None = None) -> dict:
    """
    UPDATE do item, com controle otimista quando `revisao_esperada` vem.

    A coluna `revisao` é da migração 0029. Com ela, a escrita só acontece
    se ninguém mexeu no item desde a leitura (`... where revisao = n`),
    e a revisão sobe. Sem linha de volta, ou o RLS recusou ou a versão
    mudou — a releitura diz qual dos dois.
    """
    consulta = _cliente().table(TABELA_ITENS)
    if revisao_esperada is not None:
        campos = {**campos, "revisao": int(revisao_esperada) + 1}
    pedido = consulta.update(campos).eq("id", item_id)
    if revisao_esperada is not None:
        pedido = pedido.eq("revisao", int(revisao_esperada))
    resposta = pedido.execute()
    if resposta.data:
        return resposta.data[0]
    if revisao_esperada is not None:
        atual = (_cliente().table(TABELA_ITENS).select("revisao")
                 .eq("id", item_id).limit(1).execute()).data
        if atual and int(atual[0].get("revisao") or 1) != int(revisao_esperada):
            raise ConflitoDeVersao(
                "Este item foi alterado em outra aba ou por outra pessoa "
                "depois que você o abriu. Nada foi gravado: recarregue o "
                "item e refaça a alteração sobre a versão atual.")
    raise db.ErroBanco("Não foi possível alterar este item.")


def atualizar_estimativa(item: dict, estimativa, *,
                         quantidade: Decimal | None = None,
                         decisoes: dict | None = None,
                         revisao_esperada: int | None = None) -> dict:
    """
    Regrava a estimativa depois de a seleção da cesta mudar na revisão.

    Mesma regra de `registrar_estimativa` — cesta que fecha o perfil vai
    para REVISÃO, que não fecha vai para INCOMPLETO —, mas partindo de um
    item que JÁ foi revisado: se o estado não muda, grava sem transição.
    Item COMPLETO cuja cesta mudou volta para REVISÃO (ou INCOMPLETO): a
    conclusão humana valia para a cesta anterior.
    """
    atual = EstadoItem(item.get("estado") or EstadoItem.EM_REVISAO)
    destino = (EstadoItem.EM_REVISAO if estimativa.concluida
               else EstadoItem.INCOMPLETO)
    campos = {
        "metodo": estimativa.metodo if estimativa.valor_unitario is not None
        else None,
        "preco_estimado": estimativa.valor_unitario,
        "preco_total": estimativa.valor_total(quantidade),
        "estatisticas": estatisticas_com_decisoes(estimativa, decisoes),
        "justificativa": "\n".join(estimativa.memoria),
    }
    if destino is not atual:
        if atual is EstadoItem.COMPLETO and destino is EstadoItem.INCOMPLETO:
            # COMPLETO não vai direto a INCOMPLETO (estados.py): passa
            # pela revisão, que é o que de fato aconteceu.
            item = mover_item(str(item["id"]), EstadoItem.EM_REVISAO, atual)
            atual = EstadoItem.EM_REVISAO
        estados.transitar_item(atual, destino)
        campos["estado"] = destino.value
    for chave in ("preco_estimado", "preco_total"):
        campos[chave] = _numero(campos[chave])
    try:
        return _update_item(str(item["id"]), campos, revisao_esperada)
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def obter_item(item_id: str) -> dict | None:
    try:
        resposta = (_cliente().table(TABELA_ITENS).select("*")
                    .eq("id", item_id).limit(1).execute())
        return resposta.data[0] if resposta.data else None
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def confirmar_item(item_id: str, *, atual: EstadoItem | str = EstadoItem.EM_REVISAO,
                   justificativa: str = "",
                   revisao_esperada: int | None = None) -> dict:
    """
    O ato humano que fecha o item: REVISÃO → COMPLETO.

    Só sai daqui item que passou pela revisão. `justificativa`, quando
    vem, é ACRESCENTADA à memória de cálculo — nunca a substitui. Antes
    ela sobrescrevia a memória, e o relatório imprimia só o texto do
    revisor como "memória de cálculo" (dossiê BP, tema 6b).
    """
    estados.transitar_item(EstadoItem(atual), EstadoItem.COMPLETO)
    campos: dict[str, Any] = {"estado": EstadoItem.COMPLETO.value}
    texto = justificativa.strip()
    if texto:
        linha = obter_item(item_id) or {}
        memoria = str(linha.get("justificativa") or "").rstrip()
        campos["justificativa"] = (
            (memoria + "\n" if memoria else "")
            + f"conclusão do revisor: {texto}")
    try:
        return _update_item(item_id, campos, revisao_esperada)
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def confirmar_itens(ids: list[str]) -> list[str]:
    """
    REVISÃO → COMPLETO de vários itens (a conclusão da cotação), sem
    justificativa. Devolve os que mudaram: item que saiu da revisão no
    meio do caminho fica como está. Um a um, 380 itens levavam minutos.
    """
    estados.transitar_item(EstadoItem.EM_REVISAO, EstadoItem.COMPLETO)
    feitos: list[str] = []
    try:
        for i in range(0, len(ids), LOTE_DE_IDS):
            resposta = (_cliente().table(TABELA_ITENS)
                        .update({"estado": EstadoItem.COMPLETO.value})
                        .in_("id", ids[i:i + LOTE_DE_IDS])
                        .eq("estado", EstadoItem.EM_REVISAO.value).execute())
            feitos += [str(linha["id"]) for linha in resposta.data or []]
        return feitos
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


# ---------------------------------------------------------------------------
# Referências
# ---------------------------------------------------------------------------
# Ids num `in.(…)`: a URL do PostgREST tem limite.
LOTE_DE_IDS = 50


def referencias_dos_itens(ids: list[str], pagina: int = 1000) -> dict[str, list[dict]]:
    """
    `listar_referencias` de vários itens, em poucas idas ao banco. Uma ida
    por item custava quase um segundo cada: com 380 itens, a emissão do
    relatório não abria.
    """
    saida: dict[str, list[dict]] = {str(i): [] for i in ids}
    try:
        for i in range(0, len(ids), LOTE_DE_IDS):
            lidas = 0
            while True:
                linhas = (_cliente().table(TABELA_REFERENCIAS).select("*")
                          .in_("item_id", ids[i:i + LOTE_DE_IDS])
                          .order("score", desc=True).order("id")
                          .range(lidas, lidas + pagina - 1).execute()).data or []
                for linha in linhas:
                    saida[str(linha["item_id"])].append(linha)
                lidas += len(linhas)
                if len(linhas) < pagina:
                    break
        return saida
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def registrar_referencias(
        item_id: str, coletadas: list[Referencia] | list[tuple],
        ) -> list[dict]:
    """
    Grava as referências do item. Pesquisar de novo NÃO duplica.

    Aceita `Referencia` ou o par `(Referencia, Comparabilidade)` que
    `ordenar_por_comparabilidade` devolve — assim o score explicado
    entra na mesma escrita, e não numa segunda passada que poderia
    falhar deixando referência sem explicação.

    A unicidade é (item, fonte, id externo). Em conflito, ATUALIZA o que
    o motor derivou (unidade, valor normalizado, score, status) e
    PRESERVA a evidência (`bruto`, `raw_hash`, `coletado_em`): a segunda
    coleta pode reclassificar, nunca reescrever o que a fonte devolveu
    na primeira.
    """
    if not coletadas:
        return []
    tenant = db.tenant_atual()
    registros = []
    for entrada in coletadas:
        if isinstance(entrada, tuple):
            referencia, comparabilidade = entrada[0], entrada[1]
        else:
            referencia, comparabilidade = entrada, None
        registros.append(linha_de_referencia(
            referencia, comparabilidade,
            tenant_id=tenant, item_id=item_id))
    try:
        resposta = (_cliente().table(TABELA_REFERENCIAS)
                    .upsert(registros, on_conflict=_CONFLITO_REFERENCIA)
                    .execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def listar_referencias(item_id: str,
                       status: str | None = None) -> list[dict]:
    try:
        consulta = (_cliente().table(TABELA_REFERENCIAS).select("*")
                    .eq("item_id", item_id))
        if status:
            consulta = consulta.eq("status", status)
        resposta = consulta.order("score", desc=True).execute()
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def reclassificar_referencia(referencia_id: str, status: str,
                             motivo: str | None = None, *,
                             motivos_atuais: list | None = None) -> dict:
    """
    Inclui ou exclui uma referência da cesta.

    Exclusão é MUDANÇA DE STATUS — não é apagar. A 0021 não concede
    DELETE a ninguém justamente para que este seja o único caminho:
    preço coletado que some sem rastro é o oposto de pesquisa auditável.

    Incluir exige motivo (vai para a memória de cálculo). Retirar não
    exige (pacote Jev, RF-02): sem texto, nada é acrescentado a `motivos`
    e a trilha do serviço registra o ato com `user_reason` nulo.
    """
    texto = str(motivo or "").strip()
    if not texto and status in ("selected", "warning"):
        raise ValueError("incluir referência na cesta exige motivo registrado")
    try:
        if motivos_atuais is not None:
            # quem chama acabou de ler a linha (Revisão 02: uma ida ao
            # banco a menos por clique de remover)
            motivos = list(motivos_atuais)
        else:
            atual = (_cliente().table(TABELA_REFERENCIAS).select("motivos")
                     .eq("id", referencia_id).limit(1).execute())
            motivos = list(atual.data[0]["motivos"]) if atual.data else []
        if texto and texto not in motivos:
            motivos.append(texto)
        resposta = (_cliente().table(TABELA_REFERENCIAS)
                    .update({"status": status, "motivos": motivos})
                    .eq("id", referencia_id).execute())
        if not resposta.data:
            raise db.ErroBanco("Não foi possível alterar esta referência.")
        return resposta.data[0]
    except db.ErroBanco:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


# ---------------------------------------------------------------------------
# Trilha
# ---------------------------------------------------------------------------
def registrar_evento(pesquisa_id: str, tipo: str, *,
                     ator: str | None = None, item_id: str | None = None,
                     descricao: str = "", payload: dict | None = None,
                     automatico: bool = False,
                     idempotency_key: str = "") -> dict | None:
    """
    Registra um ato na trilha. Reexecutar com a mesma chave não duplica.

    Devolve `None` quando a chave já foi gasta — o evento já está lá, e
    quem chamou não precisa distinguir "gravei agora" de "já estava
    gravado". O gatilho do banco confere que `ator` é quem está
    autenticado; passar outro é recusado com 42501.

    A trilha é registro, não regra de negócio: falha ao gravá-la NÃO
    derruba a operação que ela descreve. Mas também não é engolida —
    vira incidente com identificador de correlação, do mesmo jeito que
    o resto do app faz.
    """
    registro = {
        "pesquisa_id": pesquisa_id,
        "tenant_id": db.tenant_atual(),
        "item_id": item_id,
        "ator": ator,
        "automatico": automatico,
        "tipo": tipo,
        "descricao": descricao,
        "payload": payload or {},
        "idempotency_key": idempotency_key,
    }
    try:
        resposta = _cliente().table(TABELA_EVENTOS).insert(
            registro).execute()
        return resposta.data[0] if resposta.data else None
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        texto = str(exc).lower()
        if idempotency_key and ("duplicate" in texto or "unique" in texto):
            return None
        db.registrar_incidente(exc, contexto="trilha da pesquisa de preços")
        return None


def registrar_eventos_dos_itens(pesquisa_id: str, tipo: str, ids: list[str], *,
                                ator: str | None, descricao: str) -> None:
    """O mesmo ato em vários itens: um evento por item, numa escrita só.
    Falha vira incidente, como em `registrar_evento`."""
    registros = [{"pesquisa_id": pesquisa_id, "tenant_id": db.tenant_atual(),
                  "item_id": i, "ator": ator, "automatico": False, "tipo": tipo,
                  "descricao": descricao, "payload": {}, "idempotency_key": ""}
                 for i in ids]
    if not registros:
        return
    try:
        _cliente().table(TABELA_EVENTOS).insert(registros).execute()
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        db.registrar_incidente(exc, contexto="trilha da pesquisa de preços")


TABELA_EMISSOES = "pesquisa_preco_emissoes"


def registrar_emissao(pesquisa_id: str, emissao: dict) -> dict | None:
    """
    Registra a emissão de um relatório (migração 0029): quem, quando,
    hash do conteúdo decisório, hash do ARQUIVO e as pendências impressas.

    Append-only no banco. Sem a 0029 aplicada a tabela não existe: a
    falha vira incidente registrado e a função devolve None — o
    documento continua entregue, e a tela diz que o registro faltou.
    """
    registro = {"pesquisa_id": pesquisa_id, "tenant_id": db.tenant_atual(),
                **emissao}
    try:
        resposta = _cliente().table(TABELA_EMISSOES).insert(registro).execute()
        return resposta.data[0] if resposta.data else None
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        texto = str(exc).lower()
        if emissao.get("idempotency_key") and (
                "duplicate" in texto or "unique" in texto):
            return None
        db.registrar_incidente(exc, contexto="registro de emissão de preços")
        return None


def listar_emissoes(pesquisa_id: str, limite: int = 50) -> list[dict]:
    try:
        resposta = (_cliente().table(TABELA_EMISSOES).select("*")
                    .eq("pesquisa_id", pesquisa_id)
                    .order("criado_em", desc=True).limit(limite).execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception:  # noqa: BLE001 — sem a 0029, lista vazia
        return []


def referencias_decididas_por_humano(pesquisa_id: str,
                                     item_id: str) -> set[str]:
    """
    Ids (e identificadores externos) das referências em que uma PESSOA
    decidiu — incluiu ou excluiu, com motivo. É o que separa a escolha do
    revisor da seleção que a cotação automática fez sozinha: as duas
    gravam `selected`, e só a trilha diz quem decidiu.
    """
    try:
        linhas = (_cliente().table(TABELA_EVENTOS).select("payload")
                  .eq("pesquisa_id", pesquisa_id).eq("item_id", item_id)
                  .in_("tipo", ["referencia_incluida", "referencia_excluida"])
                  .execute()).data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001
    ids: set[str] = set()
    for linha in linhas:
        payload = linha.get("payload") or {}
        if payload.get("referencia"):
            ids.add(str(payload["referencia"]))
        ids.update(str(r) for r in payload.get("referencias") or [] if r)
    return ids


def rebaixar_referencias(referencia_ids: list[str]) -> int:
    """
    Tira da cesta, em LOTE, seleções que a cotação automática tinha feito
    sozinha e que passam do teto: voltam a `candidate`, disponíveis para
    inclusão manual. Não apaga nada; o motivo vai na trilha da busca.
    """
    feitas = 0
    for inicio in range(0, len(referencia_ids), 200):
        lote = referencia_ids[inicio:inicio + 200]
        try:
            (_cliente().table(TABELA_REFERENCIAS)
             .update({"status": "candidate"}).in_("id", lote).execute())
        except SemSessao:
            raise
        except Exception as exc:  # noqa: BLE001
            raise db._traduzir_erro(exc) from exc  # noqa: SLF001
        feitas += len(lote)
    return feitas


def listar_eventos(pesquisa_id: str, limite: int = 200) -> list[dict]:
    try:
        resposta = (_cliente().table(TABELA_EVENTOS).select("*")
                    .eq("pesquisa_id", pesquisa_id)
                    .order("criado_em", desc=True).limit(limite).execute())
        return resposta.data or []
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def buscas_da_pesquisa(pesquisa_id: str, limite: int = 20000,
                       pagina: int = 1000) -> list[dict]:
    """
    As buscas da trilha (item, data, modo), da mais nova para a mais velha.

    Paginado (15/12/2026): o PostgREST devolve no máximo mil linhas por
    pedido, e o `limit(5000)` de antes era cortado em silêncio — a cotação
    de 383 itens já tem 1.417 buscas, e o item cuja última busca caísse
    depois da milésima parecia nunca buscado.
    """
    saida: list[dict] = []
    try:
        while len(saida) < limite:
            resposta = (_cliente().table(TABELA_EVENTOS)
                        .select("item_id,criado_em,modo:payload->>modo,"
                                "expansao:payload->expansao,"
                                "desfecho:payload->>desfecho,"
                                "desfechos:payload->desfechos,"
                                "assinatura:payload->>assinatura,"
                                "adiadas:payload->fontes_adiadas")
                        .eq("pesquisa_id", pesquisa_id)
                        .in_("tipo", ["busca_concluida", "busca_falhou"])
                        .order("criado_em", desc=True).order("id", desc=True)
                        .range(len(saida), min(limite, len(saida) + pagina) - 1)
                        .execute())
            linhas = resposta.data or []
            saida.extend(linhas)
            if len(linhas) < pagina:
                break
        return saida
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001


def contexto_decisao(pesquisa_id: str, item_id: str, referencia_id: str) -> tuple:
    """Releitura autorizada por JWT + tenant + cadeia de vínculos completa."""
    tenant = db.tenant_atual()
    cliente = _cliente()
    pesquisa = (cliente.table(TABELA_PESQUISAS).select("*")
                .eq("id", pesquisa_id).eq("tenant_id", tenant).limit(1).execute()).data
    item = (cliente.table(TABELA_ITENS).select("*").eq("id", item_id)
            .eq("pesquisa_id", pesquisa_id).eq("tenant_id", tenant).limit(1).execute()).data
    referencia = (cliente.table(TABELA_REFERENCIAS).select("*")
                  .eq("id", referencia_id).eq("item_id", item_id)
                  .eq("tenant_id", tenant).limit(1).execute()).data
    if not pesquisa or not item or not referencia:
        raise SemSessao("Referência indisponível neste contexto.")
    return pesquisa[0], item[0], referencia[0]


def evento_decisao(pesquisa_id: str, item_id: str, chave: str) -> dict | None:
    """Cache durável no payload da trilha existente; sem limite de 200 eventos."""
    resposta = (_cliente().table(TABELA_EVENTOS).select("payload")
                .eq("tenant_id", db.tenant_atual()).eq("pesquisa_id", pesquisa_id)
                .eq("item_id", item_id).eq("idempotency_key", chave)
                .limit(1).execute())
    return resposta.data[0]["payload"] if resposta.data else None


def item_da_chave(pesquisa_id: str, chave: str) -> str | None:
    """O item que o ato com esta chave de idempotência já incluiu, ou None.

    A chave mora no evento de inclusão (índice único `(pesquisa_id,
    idempotency_key)` da 0021): repetir o pedido cujo retorno se perdeu
    devolve o mesmo item em vez de gravar outro (QA-12)."""
    if not chave:
        return None
    try:
        resposta = (_cliente().table(TABELA_EVENTOS).select("item_id")
                    .eq("tenant_id", db.tenant_atual()).eq("pesquisa_id", pesquisa_id)
                    .eq("idempotency_key", chave).limit(1).execute())
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001
    linha = (resposta.data or [None])[0]
    return str(linha["item_id"]) if linha and linha.get("item_id") else None


def analises_do_item(item_id: str) -> list[dict]:
    resposta = (_cliente().table(TABELA_EVENTOS).select("payload")
                .eq("tenant_id", db.tenant_atual()).eq("item_id", item_id)
                .eq("tipo", "busca_concluida").like("idempotency_key", "jev:result:%")
                .order("criado_em", desc=True).limit(1000).execute())
    return [r["payload"] for r in resposta.data or []]


def pareceres_jev(pesquisa_id: str, pagina: int = 1000) -> list[dict]:
    """
    Os pareceres do Jev gravados na trilha da pesquisa (`decisoes`), do
    mais novo ao mais velho: só o id da referência e a escolha fechada,
    sem o payload inteiro. Paginado: uma pesquisa real tem mais de mil.
    """
    saida: list[dict] = []
    try:
        while True:
            resposta = (
                _cliente().table(TABELA_EVENTOS)
                .select("criado_em,referencia_id:payload->>referencia_id,"
                        "escolha:payload->response->answers->"
                        "price_reference_mismatch->>choice")
                .eq("tenant_id", db.tenant_atual())
                .eq("pesquisa_id", pesquisa_id).eq("tipo", "busca_concluida")
                .like("idempotency_key", "jev:result:%")
                .order("criado_em", desc=True).order("id", desc=True)
                .range(len(saida), len(saida) + pagina - 1).execute())
            linhas = resposta.data or []
            saida.extend(linhas)
            if len(linhas) < pagina:
                return saida
    except SemSessao:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db._traduzir_erro(exc) from exc  # noqa: SLF001
