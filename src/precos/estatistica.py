"""
Cálculo determinístico, anomalias e formação da cesta.

Nada aqui passa por modelo de linguagem. Valor estimado vira ato
administrativo; a conta que o produz tem de ser reproduzível ao centavo,
hoje e daqui a dois anos, a partir da mesma série guardada.

Duas fronteiras que este módulo não cruza, e que valem mais que o código:

1. **outlier estatístico ≠ preço inexequível.** IQR e MAD dizem que um
   número está longe dos outros — não dizem que ele é ilegal. A
   classificação jurídica exige critério fundamentado e decisão humana
   registrada (§10). Aqui só se diz "candidato discrepante" e se mostra a
   distância da mediana;

2. **exclusão não apaga.** Referência descartada continua na série, com
   status e motivo. Pesquisa em que o preço inconveniente some não é
   auditável.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from functools import lru_cache

from .matching import Comparabilidade
from .modelo import (CENTAVO, MOTIVO_NATUREZA_NAO_COMPARAVEL,
                     NATUREZAS_COMPARAVEIS, Referencia, StatusReferencia)
from .perfil import PerfilNormativo, PADRAO

ZERO = Decimal("0")

# Limiares de SINALIZAÇÃO estatística. Não são percentuais jurídicos —
# são as convenções clássicas de Tukey (1,5×IQR) e do MAD (3 desvios
# absolutos medianos). Ficam nomeados aqui para que o relatório possa
# dizer qual critério apontou cada candidato.
FATOR_IQR = Decimal("1.5")
FATOR_MAD = Decimal("3")
# 1,4826 torna o MAD comparável ao desvio padrão numa distribuição
# normal. Sem essa constante o corte do MAD ficaria mais severo que o
# esperado e marcaria referência boa como discrepante.
CONSISTENCIA_MAD = Decimal("1.4826")


def _ordenar(valores: list[Decimal]) -> list[Decimal]:
    return sorted(valores)


def brl(valor: Decimal | None) -> str:
    """R$ 1.234,56 a partir de Decimal, sem passar por float."""
    if valor is None:
        return "(não informado)"
    q = Decimal(valor).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    inteiro, _, centavos = f"{abs(q):f}".partition(".")
    grupos = []
    while inteiro:
        grupos.insert(0, inteiro[-3:])
        inteiro = inteiro[:-3]
    sinal = "-" if q < 0 else ""
    return f"{sinal}R$ {'.'.join(grupos) or '0'},{(centavos + '00')[:2]}"


def pct(fracao: Decimal | None, casas: int = 2) -> str:
    """Fração (0,4823) → '48,23%' — o formato que o servidor confere."""
    if fracao is None:
        return "—"
    valor = (Decimal(fracao) * 100).quantize(
        Decimal(1).scaleb(-casas), rounding=ROUND_HALF_UP)
    return f"{valor:f}".replace(".", ",") + "%"


def _percentil(ordenados: list[Decimal], fracao: Decimal) -> Decimal:
    """
    Percentil por interpolação linear — o mesmo método do `statistics`
    do Python e das planilhas, para que o número confira quando o
    revisor refizer a conta no Excel.
    """
    if not ordenados:
        return ZERO
    if len(ordenados) == 1:
        return ordenados[0]
    posicao = (Decimal(len(ordenados) - 1)) * fracao
    inferior = int(posicao)
    superior = min(inferior + 1, len(ordenados) - 1)
    peso = posicao - Decimal(inferior)
    return ordenados[inferior] + (ordenados[superior] - ordenados[inferior]) * peso


def mediana(valores: list[Decimal]) -> Decimal:
    return _percentil(_ordenar(valores), Decimal("0.5"))


@dataclass
class Estatisticas:
    """Série de preços resumida. Todo campo é `Decimal`."""

    quantidade: int
    menor: Decimal
    maior: Decimal
    media: Decimal
    mediana: Decimal
    amplitude: Decimal
    desvio_padrao: Decimal
    coeficiente_variacao: Decimal
    q1: Decimal
    q3: Decimal
    iqr: Decimal
    mad: Decimal
    # a soma entra na memória de cálculo da média ("soma ÷ n")
    soma: Decimal = ZERO

    def para_relatorio(self) -> dict:
        return {k: (v if isinstance(v, int) else format(v, "f"))
                for k, v in self.__dict__.items()}


def calcular(valores: list[Decimal]) -> Estatisticas | None:
    """
    Resumo estatístico da série. `None` para série vazia — não zero, que
    afirmaria que a média é zero.
    """
    limpos = [v for v in valores if v is not None]
    if not limpos:
        return None
    ordenados = _ordenar(limpos)
    n = len(ordenados)
    soma = sum(ordenados, ZERO)
    media = soma / Decimal(n)
    med = _percentil(ordenados, Decimal("0.5"))
    q1 = _percentil(ordenados, Decimal("0.25"))
    q3 = _percentil(ordenados, Decimal("0.75"))

    if n > 1:
        variancia = sum(((v - media) ** 2 for v in ordenados),
                        ZERO) / Decimal(n - 1)
        desvio = variancia.sqrt()
    else:
        desvio = ZERO

    desvios_absolutos = _ordenar([abs(v - med) for v in ordenados])
    mad = _percentil(desvios_absolutos, Decimal("0.5"))

    return Estatisticas(
        quantidade=n,
        menor=ordenados[0],
        maior=ordenados[-1],
        media=media,
        mediana=med,
        amplitude=ordenados[-1] - ordenados[0],
        desvio_padrao=desvio,
        coeficiente_variacao=(desvio / media) if media else ZERO,
        q1=q1, q3=q3, iqr=q3 - q1, mad=mad, soma=soma,
    )


@dataclass
class Anomalia:
    """
    Sinalização estatística — jamais classificação jurídica.

    `motivo` é escrito para o usuário e diz o critério e a distância. Não
    contém, e não pode conter, as palavras "inexequível" ou "ilegal".
    """

    referencia: Referencia
    valor: Decimal
    criterio: str            # 'IQR' | 'MAD'
    distancia_da_mediana_pct: Decimal
    motivo: str

    def para_relatorio(self) -> dict:
        # O percentual vai GRAVADO: o GovBot e o relatório leem do banco,
        # e sem ele a frase "está N% distante" saía sempre vazia
        # (dossiê BP, tema 2a).
        return {"valor": format(self.valor, "f"), "criterio": self.criterio,
                "motivo": self.motivo,
                "distancia_da_mediana_pct": format(
                    self.distancia_da_mediana_pct.quantize(CENTAVO), "f"),
                "fonte_id": self.referencia.fonte.id,
                "id_externo": self.referencia.id_externo}


def _faixa_iqr(estatisticas: Estatisticas) -> tuple[Decimal, Decimal]:
    return (estatisticas.q1 - FATOR_IQR * estatisticas.iqr,
            estatisticas.q3 + FATOR_IQR * estatisticas.iqr)


def criterios_de_atipico(valor: Decimal, estatisticas: Estatisticas) -> list[str]:
    """Os critérios (IQR, MAD) pelos quais `valor` sai da faixa usual."""
    inferior, superior = _faixa_iqr(estatisticas)
    criterios = []
    if estatisticas.iqr > 0 and not (inferior <= valor <= superior):
        criterios.append("IQR")
    corte_mad = CONSISTENCIA_MAD * FATOR_MAD * estatisticas.mad
    if estatisticas.mad > 0 and abs(valor - estatisticas.mediana) > corte_mad:
        criterios.append("MAD")
    return criterios


def serie_sem_atipico(valores: list[Decimal]) -> bool:
    """Nenhum valor da série seria sinalizado por `detectar_anomalias`."""
    estatisticas = calcular(valores)
    if estatisticas is None or estatisticas.quantidade < 4:
        return True
    return not any(criterios_de_atipico(v, estatisticas) for v in valores)


def detectar_anomalias(referencias: list[Referencia],
                       estatisticas: Estatisticas) -> list[Anomalia]:
    """
    Aponta candidatos discrepantes por IQR e por MAD.

    Dois critérios porque eles falham em situações diferentes: o IQR
    perde sensibilidade em amostras muito pequenas, e o MAD fica cego
    quando mais da metade da amostra é do mesmo valor. Concordando os
    dois, a sinalização é forte; discordando, ainda assim se mostra.

    Série pequena (< 4) não é analisada: com três pontos, qualquer um
    parece distante e a sinalização viraria ruído.
    """
    if estatisticas.quantidade < 4:
        return []

    limite_inferior, limite_superior = _faixa_iqr(estatisticas)

    anomalias: list[Anomalia] = []
    for ref in referencias:
        valor = ref.valor_unitario_normalizado
        if valor is None:
            continue
        criterios = criterios_de_atipico(valor, estatisticas)
        if not criterios:
            continue

        if estatisticas.mediana:
            distancia = ((valor - estatisticas.mediana)
                         / estatisticas.mediana * 100)
        else:
            distancia = ZERO
        sentido = "acima" if distancia >= 0 else "abaixo"
        # A frase dá a BASE e o LIMITE, não só a distância: "mediana de
        # R$ X entre N preços; faixa IQR de R$ A a R$ B" é o que permite
        # ao revisor refazer a conta (dossiê BP, tema 2b).
        # Preço não é negativo: com série larga, Q1 − 1,5·IQR fica abaixo
        # de zero e a frase dizia "faixa de -R$ 52,08" (Revisão 02, D11).
        piso_exibido = max(limite_inferior, ZERO)
        anomalias.append(Anomalia(
            referencia=ref, valor=valor, criterio="+".join(criterios),
            distancia_da_mediana_pct=distancia,
            motivo=(f"o valor está {pct(abs(distancia) / 100, 0)} {sentido} "
                    f"da mediana de {brl(estatisticas.mediana)} entre "
                    f"{estatisticas.quantidade} preços (critério "
                    f"{'+'.join(criterios)}; faixa usual de "
                    f"{brl(piso_exibido)} a {brl(limite_superior)}). "
                    "Confira a contratação de origem."),
        ))
        ref.status = StatusReferencia.ALERTA
        ref.com_motivo(f"candidato discrepante pelo critério "
                       f"{'+'.join(criterios)}")
    return anomalias


# ---------------------------------------------------------------------------
# Critério percentual — SEPARADO do detector IQR/MAD, opcional e versionado
#
# O IQR/MAD não analisa série com menos de 4 preços, que é o caso típico
# (3 preços). O dossiê do BP observou outra regra, com limites por cotação
# (30% acima / 70% abaixo): um preço é "elevado" se passa da média dos
# OUTROS em mais de 30%; é "inexequível" se fica abaixo de 70% da média
# dos outros já SEM os elevados (9,66 / 22,70 = 42,56%, J10).
#
# Aqui ela é um critério de SINALIZAÇÃO, nunca de exclusão nem de juízo
# jurídico: os limites são parâmetro da cotação (não da Lei), vão para a
# memória com a base usada, e quem exclui é o revisor, com motivo. Sem
# limites configurados, nada é analisado — não há percentual universal.
# ---------------------------------------------------------------------------
VERSAO_CRITERIO_PERCENTUAL = "2026-10-16.media-dos-outros"


@dataclass
class MarcaPercentual:
    valor: Decimal
    marca: str          # 'elevado_sinalizado' | 'inexequivel_sinalizado' | 'valido'
    percentual: Decimal  # valor ÷ base × 100, duas casas
    base: Decimal | None  # média dos outros usada na comparação

    def para_relatorio(self) -> dict:
        return {"valor": format(self.valor, "f"), "marca": self.marca,
                "percentual": format(self.percentual, "f"),
                "base": None if self.base is None else format(self.base, "f")}


def analise_percentual(valores: list[Decimal], *, elevado_pct: Decimal,
                       inexequivel_pct: Decimal) -> list[MarcaPercentual]:
    """Marca cada preço contra a média dos outros (ver bloco acima)."""
    serie = [Decimal(v) for v in valores if v is not None]
    if len(serie) < 2:
        return []
    teto = Decimal(1) + Decimal(elevado_pct) / 100
    piso = Decimal(inexequivel_pct) / 100

    def media(lista):
        return sum(lista, ZERO) / Decimal(len(lista)) if lista else None

    elevados: set[int] = set()
    percentuais: dict[int, tuple[Decimal, Decimal]] = {}
    for i, valor in enumerate(serie):
        outros = media([v for j, v in enumerate(serie) if j != i])
        if outros and valor > outros * teto:
            elevados.add(i)
            percentuais[i] = (valor / outros * 100, outros)

    marcas = []
    for i, valor in enumerate(serie):
        if i in elevados:
            proporcao, base = percentuais[i]
            marcas.append(MarcaPercentual(
                valor, "elevado_sinalizado",
                proporcao.quantize(CENTAVO, ROUND_HALF_UP), base))
            continue
        base = media([v for j, v in enumerate(serie)
                      if j != i and j not in elevados])
        if base and valor < base * piso:
            marcas.append(MarcaPercentual(
                valor, "inexequivel_sinalizado",
                (valor / base * 100).quantize(CENTAVO, ROUND_HALF_UP), base))
        else:
            proporcao = (valor / base * 100) if base else Decimal(100)
            marcas.append(MarcaPercentual(
                valor, "valido", proporcao.quantize(CENTAVO, ROUND_HALF_UP),
                base))
    return marcas


def criterio_percentual_da(filtros: dict | None) -> tuple[Decimal, Decimal] | None:
    """(elevado %, inexequível %) configurados na cotação, ou None."""
    bruto = (filtros or {}).get("criterio_percentual") or {}
    try:
        elevado = Decimal(str(bruto["elevado"]))
        inexequivel = Decimal(str(bruto["inexequivel"]))
    except (KeyError, ArithmeticError, ValueError, TypeError):
        return None
    if not (0 < elevado <= 1000 and 0 < inexequivel < 100):
        return None
    return elevado, inexequivel


# ---------------------------------------------------------------------------
# Cesta
# ---------------------------------------------------------------------------
@dataclass
class Cesta:
    """As referências que sustentam a estimativa, e as que não entraram."""

    selecionadas: list[Referencia] = field(default_factory=list)
    descartadas: list[Referencia] = field(default_factory=list)
    motivos: list[str] = field(default_factory=list)
    # Elegíveis que ficaram FORA só pelo teto da cotação automática —
    # boas referências, disponíveis para o revisor incluir à mão. Vazia
    # quando não há teto (o comportamento histórico).
    excedentes: list[Referencia] = field(default_factory=list)
    # Retidas pela triagem pré-cesta (`saneamento`): desconsideradas ou em
    # revisão, com o motivo técnico. Ficam GRAVADAS para revisão e
    # reinclusão — nunca somem. `triagem` é o resultado completo, com as
    # métricas, para a trilha. Sem a política de saneamento, só as de
    # fator de conversão extremo sem respaldo (N-06), que valem sempre.
    retidas: list[Referencia] = field(default_factory=list)
    triagem: object | None = None
    # Revisão 02: suspeitas que ficam NA cesta, sinalizadas (chave →
    # avaliação), e o que a reavaliação da cesta formada decidiu.
    sinalizar: dict = field(default_factory=dict)
    recomposicao: object | None = None
    # Sugeridas pela automática que a barreira do CV (`aplicar_barreira_cv`)
    # segurou FORA da cesta: candidatas, gravadas com o motivo, à espera
    # da revisão do servidor.
    em_revisao_cv: list[Referencia] = field(default_factory=list)
    # Pacote 2.0: apresentação sem prova (conteúdo omitido, campo × texto
    # divergentes, conversão sem decisão do pedido). Candidatas à revisão
    # do servidor, nunca da cesta automática.
    em_revisao_prova: list[Referencia] = field(default_factory=list)
    # As de `retidas` que saíram pela barreira por atributo: no automático
    # só uma amostra é gravada (`retidas_a_gravar`); o resto fica contado.
    barradas_atributo: list[Referencia] = field(default_factory=list)
    # As de `retidas` por fator de conversão extremo (N-06): também por
    # amostra no automático — a mesma busca traz dezenas de caixas.
    retidas_conversao: list[Referencia] = field(default_factory=list)
    # Abaixo do piso de semelhança, mas com o atributo que define o
    # produto PROVADO (`atributos.confirmado`): vão para o servidor.
    atributo_confirmado: list[Referencia] = field(default_factory=list)
    # Flag `precos_cesta_coerente`: a cesta reprovada no CV foi refeita com
    # a primeira combinação COERENTE na mesma ordem técnica
    # (`recompor_coerente`). Vazio = não tentou; ver `para_registro`.
    coerencia: dict = field(default_factory=dict)
    # Flag `precos_atributo_provado`: o item é por pacote/caixa e não diz
    # quantas unidades vêm; a cesta usou UM conteúdo só, à espera de
    # confirmação do servidor. Vazio = o item diz, ou não é embalagem.
    embalagem: dict = field(default_factory=dict)

    @property
    def valores(self) -> list[Decimal]:
        return [r.valor_unitario_normalizado for r in self.selecionadas
                if r.valor_unitario_normalizado is not None]


# Piso de comparabilidade para entrar na cesta automática. Abaixo disso a
# referência fica disponível para o revisor incluir à mão, mas não entra
# sozinha: cesta montada com item pouco comparável é indefensável.
PISO_COMPARABILIDADE = Decimal("0.5")

# Coeficiente de variação acima do qual a série é "dispersa". É o mesmo
# corte que a regra antiga usava para trocar média por mediana; na regra
# da média ele não troca nada — marca a estimativa como provisória.
CV_DISPERSAO = Decimal("0.25")


@dataclass(frozen=True)
class PoliticaAmostraAutomatica:
    """
    Quanto a COTAÇÃO AUTOMÁTICA coleta, grava e considera por item.

    Medido em 17/10/2026: sem teto, um item com 301 candidatas por fonte
    gravava 602 referências e considerava 452 — o "301/3 considerado" da
    tela, um relatório inchado e minutos de processamento que não
    melhoram o preço. A política é uma só, para a cotação unificada e a
    rota legada, e vai VERSIONADA para a trilha de cada busca.

    * `teto` — máximo absoluto de referências que a automação põe na
      cesta de um item, contando as que já estavam lá. É teto, não meta.
      As vagas são repartidas entre as fontes (ver `selecionar_cesta`);
    * `limite_por_fonte` — quantos registros pedir a cada fonte. Limita
      QUANTO se pede, nunca QUAIS fontes: toda fonte configurada é
      consultada (até a .2 havia um `suficiente` que parava a busca no
      primeiro portal com 6 elegíveis — retirado em 21/10/2026);
    * `reserva` — elegíveis além do teto guardadas como candidatas, para o
      revisor ter alternativa sem nova consulta. O resto não é gravado: a
      trilha guarda as CONTAGENS (brutas, únicas, elegíveis), não as linhas.

    O modo MANUAL não usa esta política: o servidor pode trazer e
    escolher quantas referências a análise pedir.
    """

    # .2 (17/10/2026, medido em produção): grupo do catálogo limitado e
    # seleções ANTERIORES da automática reavaliadas sob o teto.
    # .3 (21/10/2026): todas as fontes consultadas e cesta repartida entre
    # elas — a .2 parava no primeiro portal com amostra "suficiente".
    # .4 (10/11/2026): teto de 5 e barreira do coeficiente de variação
    # antes de gravar (`aplicar_barreira_cv`). O teto recai sobre a SELEÇÃO:
    # a coleta e a reserva do revisor não encolheram.
    versao: str = "2026-11-10.teto-5.4"
    teto: int = 5
    limite_por_fonte: int = 50
    # registros por grupo do catálogo (PDM) no caminho por descrição do
    # Compras.gov; o manual continua pedindo 500
    limite_por_grupo: int = 100
    reserva: int = 10
    # barradas por atributo gravadas por item, para cada desfecho
    # (rejeitada | revisão). 19/12/2026: um item de grampo gravava ~150.
    barradas_por_desfecho: int = 10
    # Maior teto que uma versão desta política já teve. A EMISSÃO e o
    # aviso de integridade perguntam por ele, não pelo teto de hoje: cesta
    # de 6 a 15 formada sob a .3 é histórico legítimo e continua emitível;
    # acima disso, só as formadas antes de existir teto (auditoria C-4).
    teto_de_emissao: int = 15


POLITICA_AUTOMATICA = PoliticaAmostraAutomatica()


# ---------------------------------------------------------------------------
# Barreira do coeficiente de variação — antes de gravar a cesta automática
#
# A automação só põe referência na cesta se a série que RESULTARIA dela
# (escolhas de pessoa preservadas + novas elegíveis, já normalizadas,
# deduplicadas, triadas e sob o teto) tiver CV ESTRITAMENTE abaixo de
# `CV_DISPERSAO`. O CV é o de `calcular` — desvio-padrão AMOSTRAL em
# `Decimal` — comparado antes de qualquer arredondamento: 25% exatos
# REPROVAM (75, 100 e 125 → 25/100 vai para revisão; 26/11/2026 — antes
# passavam).
# Reprovada, nada some: as novas ficam candidatas, gravadas com o motivo,
# o CV e a quantidade, e o item fica pendente de revisão. Série proposta
# com menos de dois preços não tem CV — também vai para revisão.
# ---------------------------------------------------------------------------
VERSAO_BARREIRA_CV = "2026-11-26.cv-abaixo-de-25"
CV_ACIMA_DO_LIMITE = "cv_acima_do_limite"
CV_INDISPONIVEL = "cv_indisponivel"


@dataclass(frozen=True)
class BarreiraCV:
    aprovada: bool
    motivo: str               # "" | CV_ACIMA_DO_LIMITE | CV_INDISPONIVEL
    cv: Decimal | None        # exato; None = série sem CV (menos de 2 preços)
    quantidade: int           # preços da série proposta
    preservadas: int          # escolhas de pessoa que já estavam na cesta
    novas: int                # sugeridas pela automação nesta rodada

    def texto(self) -> str:
        if self.motivo == CV_INDISPONIVEL:
            return (f"{self.novas} referência(s) sugerida(s) pela cotação "
                    "automática aguardam revisão: coeficiente de variação "
                    f"indisponível (série proposta com {self.quantidade} "
                    "preço válido; são necessários ao menos 2)")
        if self.motivo == CV_ACIMA_DO_LIMITE:
            return (f"{self.novas} referência(s) sugerida(s) pela cotação "
                    "automática aguardam revisão: coeficiente de variação "
                    f"da série proposta {pct(self.cv)}, não abaixo de "
                    f"{pct(CV_DISPERSAO, 0)} ({self.quantidade} preços)")
        return ""

    def para_registro(self) -> dict:
        return {"versao": VERSAO_BARREIRA_CV, "aprovada": self.aprovada,
                "motivo": self.motivo,
                "cv": None if self.cv is None else format(self.cv, "f"),
                "cv_exibicao": None if self.cv is None else pct(self.cv),
                "limite": format(CV_DISPERSAO, "f"),
                "quantidade": self.quantidade,
                "preservadas": self.preservadas, "novas": self.novas,
                "texto": self.texto()}


def cv_aceito(cv: Decimal | None) -> bool:
    """A regra única do CV: estritamente abaixo do limite, valor exato."""
    return cv is not None and cv < CV_DISPERSAO


def cv_abaixo_do_limite(valores: list[Decimal],
                        limite: Decimal = CV_DISPERSAO) -> bool | None:
    """
    CV amostral < `limite`, decidido em aritmética RACIONAL exata — sem
    raiz quadrada nem arredondamento (pacote 2.0, CV01–CV07).

    Com S = Σp e Q = Σp², CV < L ⇔ m(mQ − S²) < L²(m − 1)S². Para L = 25%:
    16m(mQ − S²) < (m − 1)S². `None` para série com menos de 2 preços (CV
    indisponível); 75, 100 e 125 dão os dois lados iguais — reprova.
    """
    serie = [Fraction(v) for v in valores if v is not None]
    m = len(serie)
    if m < 2:
        return None
    s = sum(serie, Fraction(0))
    q = sum((v * v for v in serie), Fraction(0))
    if s <= 0:
        return None
    lim = Fraction(limite)
    return m * (m * q - s * s) < lim * lim * (m - 1) * s * s


def avaliar_barreira_cv(preservados: list[Decimal],
                        novos: list[Decimal]) -> BarreiraCV:
    """A série proposta (preservados + novos) passa pela regra do CV?"""
    serie = [v for v in [*preservados, *novos] if v is not None]
    resumo = calcular(serie) if len(serie) >= 2 else None
    cv = resumo.coeficiente_variacao if resumo is not None else None
    base = dict(cv=cv, quantidade=len(serie), preservadas=len(preservados),
                novas=len(novos))
    if not novos:
        # nada a acrescentar: a automação não mexe na cesta de pessoa
        return BarreiraCV(aprovada=True, motivo="", **base)
    if cv is None:
        return BarreiraCV(aprovada=False, motivo=CV_INDISPONIVEL, **base)
    # a decisão é a racional exata; o `cv` decimal fica para exibição
    if not cv_abaixo_do_limite(serie):
        return BarreiraCV(aprovada=False, motivo=CV_ACIMA_DO_LIMITE, **base)
    return BarreiraCV(aprovada=True, motivo="", **base)


# ---------------------------------------------------------------------------
# Cesta coerente (22/12/2026, flag `precos_cesta_coerente`)
#
# Medido em produção no caso de 210 itens (19/12): nenhum item saiu cotado
# pela automação. 127 itens ficaram "amostra insuficiente" com 19 elegíveis
# em média, e os 55 "ok" (24 elegíveis) também — a cesta das 5 primeiras na
# ordem técnica reprovava no CV (apagador: 182 elegíveis, mediana R$ 4,37,
# cesta com CV de 36,6%) e ia inteira para revisão.
#
# A regra "nunca por preço" continua: a ordem é a técnica (prioridade de
# fonte, comparabilidade, rodízio por fonte), e o preço NÃO escolhe — só
# VETA o conjunto incoerente. Entre as `JANELA_COERENCIA` primeiras da
# ordem, vale a combinação de menor soma de posições (desempate: a
# lexicográfica) cuja série, com as escolhas de pessoa, passa na regra
# exata do CV E não tem preço atípico (IQR/MAD, `detectar_anomalias`) —
# senão a cesta refeita só troca "revisar CV" por "revisar atípico"
# (medido: 12 dos 19 itens recompostos no lote de desenvolvimento). Nenhuma preferência por barato ou caro: duas combinações
# de mesma soma de posições ficam na ordem das posições, nunca do valor.
# Tenta 5, depois 4, depois 3 — nunca menos que `MINIMO_COERENTE` na cesta,
# contando as escolhas de pessoa (com 3 delas, uma nova basta). Sem
# combinação coerente, tudo fica como antes (revisão pelo CV).
# ---------------------------------------------------------------------------
VERSAO_COERENCIA = "2026-12-22.coerencia.4"
JANELA_COERENCIA = 25
MINIMO_COERENTE = 3
MOTIVO_FORA_PELA_COERENCIA = (
    "elegível, fora da cesta automática: com ela a série proposta não "
    "ficava abaixo do CV de 25% — disponível para inclusão manual")


@lru_cache(maxsize=64)
def _combinacoes_por_posicao(n: int, k: int) -> tuple[tuple[int, ...], ...]:
    """Combinações de k posições entre n, em ordem de (soma, lexicográfica)."""
    from itertools import combinations

    return tuple(sorted(combinations(range(n), k), key=lambda c: (sum(c), c)))


def recompor_coerente(cesta: "Cesta", preservados: list[Decimal], *,
                      alvo: int | None = None) -> bool:
    """
    Refaz `cesta.selecionadas` com a primeira combinação coerente na ordem
    técnica (selecionadas, depois excedentes). Devolve True se achou; a
    trilha fica em `cesta.coerencia`. Não toca em nada quando não acha.
    """
    na_cesta = {id(r) for r in cesta.selecionadas}
    ordem = [r for r in cesta.selecionadas + cesta.excedentes
             if r.valor_unitario_normalizado is not None
             and (id(r) in na_cesta
                  or r.chave_dedupe not in cesta.sinalizar)][:JANELA_COERENCIA]
    # `alvo`: tamanho que a cesta TINHA (depois do Jev, maior que o que
    # restou nela); sem ele, o de agora
    alvo = len(cesta.selecionadas) if alvo is None else int(alvo)
    tentadas = 0
    registro = {"versao": VERSAO_COERENCIA, "janela": len(ordem),
                "alvo": alvo, "achou": False}
    # pré-filtro em ponto flutuante, com folga: só o conjunto que ele deixa
    # passar vai para a regra EXATA, que é quem decide
    reais = [float(r.valor_unitario_normalizado) for r in ordem]
    fixos = [float(v) for v in preservados if v is not None]
    s0, q0, m0 = sum(fixos), sum(v * v for v in fixos), len(fixos)
    lim2 = float(CV_DISPERSAO) ** 2
    # o mínimo é da CESTA, não das novas: escolha de pessoa conta nele
    piso = max(1, MINIMO_COERENTE - len(fixos))
    for k in range(min(alvo, len(ordem)), piso - 1, -1):
        for posicoes in _combinacoes_por_posicao(len(ordem), k):
            tentadas += 1
            s = s0 + sum(reais[i] for i in posicoes)
            q = q0 + sum(reais[i] * reais[i] for i in posicoes)
            m = m0 + k
            if s <= 0 or m * (m * q - s * s) >= lim2 * (m - 1) * s * s * 1.000001:
                continue
            valores = [ordem[i].valor_unitario_normalizado for i in posicoes]
            serie = [*preservados, *valores]
            if cv_abaixo_do_limite(serie) and serie_sem_atipico(serie):
                escolhidas = [ordem[i] for i in posicoes]
                _trocar_cesta(cesta, escolhidas)
                registro.update(achou=True, k=k, posicoes=list(posicoes),
                                tentadas=tentadas)
                cesta.coerencia = registro
                return True
    registro["tentadas"] = tentadas
    cesta.coerencia = registro
    return False


def _trocar_cesta(cesta: "Cesta", escolhidas: list[Referencia]) -> None:
    motivo_teto = ("elegível, fora da cesta automática pelo teto de "
                   "referências da cotação automática — disponível para "
                   "inclusão manual")
    ficam = {id(r) for r in escolhidas}
    saem = [r for r in cesta.selecionadas if id(r) not in ficam]
    fora = {id(r) for r in cesta.excedentes}
    cesta.excedentes = [r for r in cesta.excedentes if id(r) not in ficam]
    for referencia in escolhidas:
        if id(referencia) in fora:
            if motivo_teto in referencia.motivos:
                referencia.motivos.remove(motivo_teto)
            referencia.status = StatusReferencia.SELECIONADA
    for referencia in saem:
        referencia.status = StatusReferencia.CANDIDATA
        referencia.com_motivo(MOTIVO_FORA_PELA_COERENCIA)
    cesta.selecionadas = list(escolhidas)
    cesta.excedentes = saem + cesta.excedentes


def aplicar_barreira_cv(cesta: "Cesta",
                        preservados: list[Decimal] | None = None,
                        coerente: bool = False) -> BarreiraCV:
    """
    Avalia a cesta que a automação montou e, reprovada, devolve as
    selecionadas à REVISÃO MANUAL (`cesta.em_revisao_cv`), com o motivo. A
    cesta fica só com o que já era de pessoa — vazia, se não havia nada.

    `coerente` (flag `precos_cesta_coerente`): antes de desistir, procura
    a primeira combinação coerente na mesma ordem técnica
    (`recompor_coerente`) e reavalia.
    """
    barreira = avaliar_barreira_cv(list(preservados or []), cesta.valores)
    if barreira.aprovada:
        return barreira
    if coerente and cesta.selecionadas and \
            recompor_coerente(cesta, list(preservados or [])):
        barreira = avaliar_barreira_cv(list(preservados or []), cesta.valores)
        if barreira.aprovada:
            return barreira
    for referencia in cesta.selecionadas:
        # "Para conferência" na tela (13/11/2026): a pendência do CV é do
        # servidor decidir, e como candidata ela sumia entre as demais
        referencia.status = StatusReferencia.REVISAO_MANUAL
        referencia.com_motivo(
            "sugerida pela cotação automática, fora da cesta até revisão: "
            + ("coeficiente de variação indisponível (menos de 2 preços "
               "na série proposta)" if barreira.motivo == CV_INDISPONIVEL
               else f"coeficiente de variação da série proposta "
                    f"{pct(barreira.cv)}, não abaixo de {pct(CV_DISPERSAO, 0)}"))
    cesta.em_revisao_cv = list(cesta.selecionadas)
    cesta.selecionadas = []
    cesta.motivos.append(barreira.texto())
    return barreira


def registrar_barreira(estimativa: "Estimativa",
                       barreira: dict | None) -> None:
    """Leva a barreira reprovada para a memória e as pendências do item."""
    if not barreira or barreira.get("aprovada", True):
        return
    estimativa.barreira_cv = dict(barreira)
    texto = str(barreira.get("texto") or "")
    if texto:
        estimativa.memoria.append(texto)
        estimativa.pendencias.append(texto)


# Classes de `equivalencia` que a cotação automática nunca põe na cesta.
FORA_DA_CESTA = ("similar", "incompativel")


def selecionar_cesta(
    ranqueadas: list[tuple[Referencia, Comparabilidade]],
    perfil: PerfilNormativo = PADRAO,
    piso: Decimal = PISO_COMPARABILIDADE,
    teto: int | None = None,
    saneamento=None,
    texto_item: str = "",
    prova_estrita: bool = False,
    *,
    motor_v2: bool = False,
    quantidade_item=None,
) -> Cesta:
    """
    Monta a cesta por COMPARABILIDADE e prioridade de fonte — nunca por
    preço.

    Na cotação automática com teto o V2 seleciona por composição de fontes,
    diversidade de compradores e ordem técnica, respeitando as vagas livres.
    Para chamadas legadas a ordem é fonte de maior prioridade e dentro
    dela a maior comparabilidade. "Pegue os três menores" produziria uma
    cesta falsa, barata e incomparável (§12).

    `teto` (cotação automática): as vagas são repartidas entre as FONTES,
    em rodízio (`_rodizio_por_fonte`) — uma de cada fonte por rodada, a
    fonte de maior prioridade normativa abrindo cada rodada. Um portal com
    centenas de preços não ocupa a cesta inteira e cala os demais; fonte
    com uma única referência elegível também entra. As que sobram ficam
    CANDIDATAS em `excedentes`, com o motivo. `None` = sem teto,
    exatamente como antes.

    `saneamento` (`saneamento.PoliticaSaneamento`, flag
    `precos_saneamento_pre_cesta`): as referências que alcançam o piso de
    comparabilidade passam ANTES pela triagem do item — invalidação
    objetiva e suspeita estatística corroborada. Só as elegíveis concorrem
    à cesta; as demais ficam em `retidas`, com status e motivo técnico.
    `None` = sem triagem, exatamente como antes.

    `prova_estrita` (flag `precos_atributo_provado`): toda característica do
    nome do item precisa estar escrita na fonte (`prova`), e pacotes de
    conteúdo diferente ou não informado não se misturam na cesta.
    """
    cesta = Cesta()
    prioridade = {tipo: i for i, tipo
                  in enumerate(perfil.prioridade_de_fontes)}

    # Segunda auditoria de 18/10/2026 (N-06): fator de conversão extremo
    # sem respaldo dos pares sai antes da triagem — um preço multiplicado
    # por 500 também desloca a mediana com que a triagem julga os outros.
    # Auditoria de 18/10/2026 (C-1): o atributo que define o produto
    # (formato, numeração, tipo, finalidade) é confrontado com o item
    # ANTES da triagem — produto diferente não entra na estatística.
    # 22/12/2026: o atributo vem ANTES da conversão. Grampo 23/13 vendido
    # em caixa de 5.000 é outro produto, não conversão a conferir; e os
    # pares que respaldam a conversão são do mesmo produto.
    ranqueadas = _barreira_de_apresentacao(ranqueadas, cesta, texto_item)
    if saneamento is not None:
        ranqueadas = _barreira_de_atributos(ranqueadas, cesta, texto_item,
                                            prova_estrita)
    ranqueadas = _barreira_de_conversao(ranqueadas, cesta)
    if saneamento is not None and prova_estrita:
        ranqueadas = _barreira_de_conteudo(ranqueadas, cesta, texto_item, piso)
    if saneamento is not None:
        ranqueadas = _triagem_pre_cesta(ranqueadas, cesta, piso, saneamento,
                                        texto_item)

    elegiveis = []
    for referencia, comparabilidade in ranqueadas:
        if referencia.valor_unitario_normalizado is None:
            referencia.status = StatusReferencia.REJEITADA
            if comparabilidade is not None and \
                    comparabilidade.classe_equivalencia == "incompativel":
                referencia.com_motivo("[barreira por atributo] "
                                      + comparabilidade.equivalencia.explicacao)
            cesta.descartadas.append(referencia)
            continue
        # A natureza é conferida ANTES da comparabilidade, e a ordem
        # importa: um valor estimado pelo órgão de origem pode ser
        # perfeitamente comparável — mesmo produto, mesma unidade, mesma
        # região — e é exatamente por isso que ele passaria no piso e
        # entraria na cesta. Comparabilidade responde "é o mesmo
        # produto?"; natureza responde "este número é um preço?". Só a
        # segunda impede a estimativa da Administração de se apoiar na
        # estimativa de outra Administração.
        if referencia.natureza_valor not in NATUREZAS_COMPARAVEIS:
            referencia.status = StatusReferencia.REVISAO_MANUAL
            referencia.com_motivo(MOTIVO_NATUREZA_NAO_COMPARAVEL.format(
                rotulo=referencia.rotulo_da_natureza))
            cesta.descartadas.append(referencia)
            continue
        # Recuperar não é aceitar (`equivalencia`): similar sem prova de
        # atributo essencial fica com o servidor; divergência essencial sai
        # da série, com a autoria do sistema ("[barreira por atributo]").
        classe = getattr(comparabilidade, "classe_equivalencia", "")
        if classe in FORA_DA_CESTA:
            explicacao = comparabilidade.equivalencia.explicacao
            if classe == "incompativel":
                referencia.status = StatusReferencia.REJEITADA
                referencia.com_motivo(f"[barreira por atributo] {explicacao}")
            else:
                referencia.status = StatusReferencia.REVISAO_MANUAL
                referencia.com_motivo(f"{explicacao} — disponível para "
                                      "inclusão manual, com o comparativo")
            cesta.descartadas.append(referencia)
            if saneamento is not None and comparabilidade.score >= piso:
                # antes era a triagem que as gravava para o servidor; agora
                # entram na amostra das barradas, com o motivo certo
                cesta.retidas.append(referencia)
                cesta.barradas_atributo.append(referencia)
            continue
        if comparabilidade.score < piso:
            referencia.status = StatusReferencia.REVISAO_MANUAL
            referencia.com_motivo(
                f"comparabilidade {comparabilidade.percentual}% abaixo do "
                f"piso automático — disponível para inclusão manual")
            cesta.descartadas.append(referencia)
            provado = _atributo_provado(texto_item, referencia)
            if provado:
                referencia.com_motivo(f"mesma {provado} do item; a redação "
                                      "da fonte difere — confira e inclua")
                cesta.atributo_confirmado.append(referencia)
            continue
        elegiveis.append((referencia, comparabilidade))

    limite = len(elegiveis) if teto is None else max(0, int(teto))
    if motor_v2:
        from .sombra import ordenar_oficial

        elegiveis, limite = ordenar_oficial(
            elegiveis, quantidade_item, limite)
    else:
        elegiveis.sort(key=lambda par: (
            prioridade.get(par[0].fonte.tipo, 99), -par[1].score))
        if teto is not None:
            elegiveis = _rodizio_por_fonte(elegiveis)

    escolhidas = [r for r, _ in elegiveis[:limite]]
    reservas = [r for r, _ in elegiveis[limite:]]
    if saneamento is not None and teto is not None and escolhidas:
        # Revisão 02: a cesta formada pelo teto é reavaliada e reposta com
        # as próximas elegíveis — o que destoa NA cesta não fica nela por
        # falha de fluxo, e o que sai não some (status e motivo).
        escolhidas, reservas = _recompor(escolhidas, reservas, cesta,
                                         saneamento, texto_item)
    for referencia in escolhidas:
        referencia.status = StatusReferencia.SELECIONADA
        cesta.selecionadas.append(referencia)
        avaliacao = cesta.sinalizar.get(referencia.chave_dedupe)
        if avaliacao is not None:
            from . import saneamento as saneamento_mod

            referencia.status = StatusReferencia.ALERTA
            referencia.com_motivo(saneamento_mod.motivo_da_sinalizacao(
                avaliacao, saneamento.versao))
    por_chave = {r.chave_dedupe: (r, c) for r, c in elegiveis}
    for referencia, _ in (por_chave[r.chave_dedupe] for r in reservas):
        referencia.status = StatusReferencia.CANDIDATA
        # sem o número: numa reconsulta o teto que sobra é menor que o da
        # política, e "teto de 2" leria como regra diferente
        if motor_v2 and not limite and teto:
            referencia.com_motivo("seleção V2 sem cesta suficiente — disponível para revisão")
        else:
            referencia.com_motivo(
                "elegível, fora da cesta automática pelo teto de referências "
                "da cotação automática — disponível para inclusão manual")
        cesta.excedentes.append(referencia)

    # retidas pela triagem (atributo, conversão, saneamento) não são "abaixo
    # da comparabilidade": o motivo delas já está nelas (vem do #184)
    if not cesta.selecionadas and not cesta.excedentes and not cesta.retidas:
        cesta.motivos.append(
            "nenhuma referência atingiu a comparabilidade mínima")
    return cesta


def _atributo_provado(texto_item: str, referencia: Referencia) -> str:
    from . import atributos

    return (atributos.confirmado(texto_item, referencia.descricao_original)
            if texto_item else "")


def retidas_a_gravar(cesta: Cesta, politica: PoliticaAmostraAutomatica,
                     ja_gravadas: set[tuple[str, str]] = frozenset()
                     ) -> list[Referencia]:
    """
    As retidas que a cotação automática grava. Todas, menos as barradas por
    atributo e as de conversão extrema, que entram por amostra
    (`barradas_por_desfecho` por grupo, na ordem da comparabilidade):
    centenas de grampos de outra bitola ou de caixas de 5.000 não ajudam a
    revisão. A que JÁ tem linha no item é sempre regravada, para o status
    antigo não sobreviver, e ocupa a amostra; o total vai para a trilha.
    """
    grupo = {id(r): ("atributo", r.status) for r in cesta.barradas_atributo}
    grupo.update({id(r): ("conversao",) for r in cesta.retidas_conversao})

    def gravada(r: Referencia) -> bool:
        return (r.fonte.id, r.id_externo) in ja_gravadas

    vagas: dict = {}
    for r in cesta.retidas:
        if id(r) in grupo:
            g = grupo[id(r)]
            vagas.setdefault(g, politica.barradas_por_desfecho)
            vagas[g] -= gravada(r)
    saida = []
    for r in cesta.retidas:
        g = grupo.get(id(r))
        if g is not None and not gravada(r):
            if vagas[g] <= 0:
                continue
            vagas[g] -= 1
        saida.append(r)
    return saida


def _rodizio_por_fonte(elegiveis):
    """
    Reordena as elegíveis em rodízio por fonte, sem perder nenhuma.

    Entra a lista já na ordem de prioridade normativa e comparabilidade.
    As fontes ficam na ordem em que aparecem nela (a de maior prioridade e
    melhor referência primeiro); cada rodada toma a melhor referência
    ainda não usada de cada fonte. Dentro de uma fonte a ordem não muda.

    Com teto de 15 e dois portais fartos, a cesta sai 8 + 7, não 15 + 0.
    """
    grupos: dict[str, list] = {}
    for par in elegiveis:
        fonte = par[0].fonte
        chave = getattr(fonte, "id", "") or getattr(fonte, "nome", "")
        grupos.setdefault(chave, []).append(par)
    filas = list(grupos.values())
    saida = []
    for rodada in range(max((len(f) for f in filas), default=0)):
        saida.extend(f[rodada] for f in filas if rodada < len(f))
    return saida


def _contradita(referencia, comparabilidade, texto_item: str) -> bool:
    """Outro produto pela equivalência ou pelo atributo do item: essa
    contradição prevalece sobre a falta de prova da apresentação."""
    if getattr(comparabilidade, "classe_equivalencia", "") == "incompativel":
        return True
    if not texto_item:
        return False
    from . import atributos

    achado = atributos.conflito_da_referencia(texto_item, referencia)
    return achado is not None and achado.tipo == atributos.CONTRADIZ


def _barreira_de_apresentacao(ranqueadas, cesta: Cesta, texto_item: str = ""):
    """
    Apresentação sem prova (`apresentacao`, pacote 2.0) sai da disputa
    antes da estatística: revisão quando falta prova ou a fonte se
    contradiz (`em_revisao_prova`, disponível ao servidor), rejeitada
    quando a apresentação exata foi contrariada. Referência que já é OUTRO
    produto segue para as barreiras de produto, que dão o motivo certo —
    uma contradição prevalece sobre a omissão.
    """
    seguem = []
    for referencia, comparabilidade in ranqueadas:
        decisao = (referencia.apresentacao or {}).get("decisao")
        if decisao not in ("revisao", "veto") and \
                (referencia.identidade or {}).get("conflito"):
            decisao = "revisao"          # conflito de identidade entre portais
        if decisao not in ("revisao", "veto") or _contradita(
                referencia, comparabilidade, texto_item):
            seguem.append((referencia, comparabilidade))
            continue
        cesta.descartadas.append(referencia)
        if decisao == "revisao":
            referencia.status = StatusReferencia.REVISAO_MANUAL
            cesta.em_revisao_prova.append(referencia)
        else:
            referencia.status = StatusReferencia.REJEITADA
    return seguem


def _barreira_de_conversao(ranqueadas, cesta: Cesta):
    """
    Fator de conversão ≥ 10× ou ≤ 0,1× só concorre à cesta automática
    com o respaldo de ao menos 3 referências SEM conversão do mesmo item
    (preço praticado), e com o valor convertido entre 1/3 e 3× da mediana
    delas (`unidades.conversao_extrema`). Sem esse respaldo vai para
    revisão manual, GRAVADA em `retidas` com o fator, os dois preços e a
    regra no motivo. Quem confere a capacidade na fonte pode reincluir.
    """
    from . import unidades

    pares = [v for v in (
        unidades.sem_conversao(r.valor_unitario_original,
                               r.valor_unitario_normalizado)
        for r, _ in ranqueadas if r.natureza_valor in NATUREZAS_COMPARAVEIS)
        if v is not None]
    seguem = []
    for referencia, comparabilidade in ranqueadas:
        extrema = unidades.conversao_extrema(
            referencia.valor_unitario_original,
            referencia.valor_unitario_normalizado, pares)
        if extrema is None:
            seguem.append((referencia, comparabilidade))
            continue
        referencia.status = StatusReferencia.REVISAO_MANUAL
        referencia.com_motivo(extrema.motivo())
        cesta.retidas.append(referencia)
        cesta.retidas_conversao.append(referencia)
    return seguem


def _barreira_de_conteudo(ranqueadas, cesta: Cesta, texto_item: str, piso):
    """
    Item por pacote ou caixa que não diz quantas unidades vêm nela: a cesta
    só soma referências do MESMO conteúdo declarado (o mais frequente entre
    as comparáveis; o preço não escolhe). As outras vão para revisão com o
    motivo, e o item não fica pronto: quem define a embalagem é o servidor.
    """
    from . import apresentacao, atributos, prova

    item = atributos._norm(texto_item)
    # "85 FOLHAS" do espiral é capacidade, não conteúdo: mesma leitura de
    # `apresentacao.avaliar`, senão nenhuma das duas conferia a embalagem
    folhas = not apresentacao._folha_e_atributo(texto_item)
    if not item or apresentacao.conteudo_do_texto(texto_item, folhas=folhas) is not None:
        return ranqueadas               # `apresentacao` já exige e converte
    # "CX 12X1": o item diz o conteúdo numa forma que `apresentacao` não lê
    como_unidade = prova.folha_e_unidade(item)
    pedido = prova.conteudo_do_pacote(item, folhas=como_unidade)

    def disputa(r, c) -> bool:
        return (r.unidade_normalizada in prova.EMBALAGENS_SEM_CONTEUDO
                and r.valor_unitario_normalizado is not None
                and r.natureza_valor in NATUREZAS_COMPARAVEIS
                and c is not None and c.score >= piso)

    conteudos = {id(r): prova.conteudo_do_pacote(
        atributos._norm(r.descricao_original), r.capacidade_embalagem,
        folhas=como_unidade)
        for r, c in ranqueadas if disputa(r, c)}
    if not conteudos:
        return ranqueadas
    adotado = pedido or prova.conteudo_dominante(list(conteudos.values()))
    seguem = []
    for referencia, comparabilidade in ranqueadas:
        conteudo = conteudos.get(id(referencia))
        if conteudo is None or (adotado and conteudo == adotado):
            seguem.append((referencia, comparabilidade))
            continue
        referencia.status = StatusReferencia.REVISAO_MANUAL
        referencia.com_motivo(
            (f"embalagem com {conteudo} na fonte; o item pede {pedido}"
             if conteudo and pedido else
             f"embalagem com {conteudo} na fonte; o item não diz o conteúdo e a cesta "
             f"usa só embalagens com {adotado}" if conteudo else
             "a fonte não informa quantas unidades vêm na embalagem; o item pede "
             f"{pedido}" if pedido else
             "a fonte não informa quantas unidades vêm na embalagem, e o item também não")
            + "; requer conferência [barreira por atributo]")
        cesta.retidas.append(referencia)
        cesta.barradas_atributo.append(referencia)
    if pedido:
        return seguem                   # nada a definir: o item já diz
    cesta.embalagem = {
        "adotado": adotado, "com_o_adotado": sum(
            1 for c in conteudos.values() if adotado and c == adotado),
        "outro_conteudo": sum(1 for c in conteudos.values() if c and c != adotado),
        "nao_informado": sum(1 for c in conteudos.values() if not c)}
    return seguem


def _barreira_de_atributos(ranqueadas, cesta: Cesta, texto_item: str,
                           rigor: bool = False):
    """
    Tira da disputa o que a própria descrição da fonte mostra ser outro
    produto (rejeitada) ou não permite conferir (revisão). As duas ficam
    em `retidas` com o motivo, para o servidor reincluir se discordar; a
    cotação automática grava uma amostra e conta o resto na trilha
    (`retidas_a_gravar`).
    """
    from . import atributos

    if not texto_item:
        return ranqueadas
    seguem = []
    for referencia, comparabilidade in ranqueadas:
        achado = atributos.conflito_da_referencia(texto_item, referencia,
                                                  rigor=rigor)
        if achado is None:
            seguem.append((referencia, comparabilidade))
            continue
        referencia.status = (StatusReferencia.REJEITADA
                             if achado.tipo == atributos.CONTRADIZ
                             else StatusReferencia.REVISAO_MANUAL)
        referencia.com_motivo(atributos.motivo(achado))
        cesta.retidas.append(referencia)
        cesta.barradas_atributo.append(referencia)
    return seguem


def _triagem_pre_cesta(ranqueadas, cesta: Cesta, piso: Decimal, politica,
                      texto_item: str):
    """
    Roda o motor de saneamento sobre as COMPARÁVEIS (score ≥ piso) e
    devolve só o que segue para a seleção: as elegíveis e as abaixo do
    piso (que a seleção trata como sempre tratou).
    """
    from . import saneamento

    def entra(referencia, comparabilidade) -> bool:
        # invalidação objetiva vale para qualquer referência; a estatística,
        # só para as comparáveis (o motor não mistura objetos diferentes).
        # Similar e incompatível nunca entram na cesta, então também não
        # formam a mediana que julga as outras: no item 377 (27/12/2026),
        # luvas e joelhos a R$ 8,60 tiravam os tubos certos, de R$ 25 a 45.
        return (comparabilidade.score >= piso
                and getattr(comparabilidade, "classe_equivalencia", "")
                not in FORA_DA_CESTA
                or referencia.valor_unitario_normalizado is None
                or not referencia.tem_preco)

    analisadas = [(r, c) for r, c in ranqueadas if entra(r, c)]
    triagem = saneamento.avaliar(
        [saneamento.observacao_da_referencia(r) for r, _ in analisadas],
        politica, texto_item=texto_item)
    cesta.triagem = triagem
    por_chave = triagem.por_id()
    seguem = []
    for referencia, comparabilidade in ranqueadas:
        avaliacao = (por_chave.get(referencia.chave_dedupe)
                     if entra(referencia, comparabilidade) else None)
        if avaliacao is None or avaliacao.desfecho == saneamento.ELEGIVEL:
            seguem.append((referencia, comparabilidade))
            continue
        if saneamento.fica_sinalizada_na_cesta(avaliacao, politica):
            # amostra pequena: segue para a cesta e é marcada lá
            cesta.sinalizar[referencia.chave_dedupe] = avaliacao
            seguem.append((referencia, comparabilidade))
            continue
        referencia.status = StatusReferencia(
            saneamento.status_do_desfecho(avaliacao.desfecho))
        referencia.com_motivo(saneamento.motivo_da_avaliacao(
            avaliacao, triagem.versao))
        cesta.descartadas.append(referencia)
        if saneamento.retem(avaliacao):
            cesta.retidas.append(referencia)
    return seguem


def _recompor(escolhidas: list, reservas: list, cesta: Cesta, politica,
              texto_item: str) -> tuple[list, list]:
    """
    Reavalia a cesta formada pelo teto (`saneamento.recompor_cesta`) e
    aplica o desfecho: quem sai leva status e motivo e fica GRAVADO
    (`retidas`); quem fica sem alternativa é sinalizado na cesta.
    """
    from . import saneamento

    feito = saneamento.recompor_cesta(escolhidas, reservas, politica,
                                      texto_item=texto_item)
    cesta.recomposicao = feito
    for referencia, avaliacao in feito.saidas:
        cesta.sinalizar.pop(referencia.chave_dedupe, None)
        referencia.status = StatusReferencia(
            saneamento.status_do_desfecho(avaliacao.desfecho))
        referencia.com_motivo(saneamento.motivo_da_avaliacao(
            avaliacao, politica.versao))
        cesta.descartadas.append(referencia)
        cesta.retidas.append(referencia)
    cesta.sinalizar.update(feito.sinalizadas)
    return feito.selecionadas, feito.reservas


# ---------------------------------------------------------------------------
# Estimativa
# ---------------------------------------------------------------------------
@dataclass
class Estimativa:
    """
    O preço estimado de um item e tudo o que o justifica.

    `status` é `CONCLUIDO` ou `INCOMPLETO`. Nunca se fabrica a terceira
    referência para "fechar" a regra dos três — a pesquisa fica
    incompleta e diz por quê.
    """

    valor_unitario: Decimal | None
    metodo: str
    status: str                       # 'CONCLUIDO' | 'INCOMPLETO'
    estatisticas: Estatisticas | None
    cesta: Cesta
    anomalias: list[Anomalia] = field(default_factory=list)
    memoria: list[str] = field(default_factory=list)
    perfil_id: str = PADRAO.id
    # O que o REVISOR precisa decidir antes de concluir o item: a média é
    # de referências "elegíveis e aprovadas", e discrepante ou série
    # dispersa ainda não aprovados tornam o número provisório.
    pendencias: list[str] = field(default_factory=list)
    # Marcas do critério percentual da cotação, quando configurado.
    marcas_percentuais: list[MarcaPercentual] = field(default_factory=list)
    criterio_percentual: tuple[Decimal, Decimal] | None = None
    # Exceção formal à regra dos três aplicada nesta estimativa.
    excecao_aplicada: bool = False
    # (valor pelo método, valor adotado) quando o teto da mediana do
    # perfil mudou o preço — o relatório mostra os dois (Revisão 02, D15).
    ajuste_teto: tuple[Decimal, Decimal] | None = None
    # Barreira do CV reprovada na última cotação automática
    # (`BarreiraCV.para_registro`); some no primeiro recálculo por decisão
    # de pessoa — a revisão é exatamente essa decisão.
    barreira_cv: dict | None = None

    @property
    def concluida(self) -> bool:
        return self.status == "CONCLUIDO"

    @property
    def provisoria(self) -> bool:
        """Tem valor, mas depende de análise crítica humana (ver `pendencias`)."""
        return bool(self.pendencias)

    def valor_total(self, quantidade: Decimal | None) -> Decimal | None:
        if self.valor_unitario is None or quantidade is None:
            return None
        return (self.valor_unitario * quantidade).quantize(
            CENTAVO, rounding=ROUND_HALF_UP)

    def para_relatorio(self) -> dict:
        return {
            **({"barreira_cv": self.barreira_cv} if self.barreira_cv else {}),
            "valor_unitario": None if self.valor_unitario is None
            else format(self.valor_unitario, "f"),
            "metodo": self.metodo,
            "status": self.status,
            "perfil": self.perfil_id,
            "estatisticas": self.estatisticas.para_relatorio()
            if self.estatisticas else None,
            # "selecionadas" é o nome histórico do campo e continua aqui
            # para ler pesquisas antigas; o número é o de CONSIDERADAS no
            # cálculo (a cesta já exclui quem não tem preço normalizado).
            "selecionadas": len(self.cesta.selecionadas),
            "consideradas": len(self.cesta.selecionadas),
            "descartadas": len(self.cesta.descartadas),
            "pendencias": list(self.pendencias),
            "anomalias": [a.para_relatorio() for a in self.anomalias],
            "marcas_percentuais": [m.para_relatorio()
                                   for m in self.marcas_percentuais],
            "criterio_percentual": None if self.criterio_percentual is None
            else {"elevado": format(self.criterio_percentual[0], "f"),
                  "inexequivel": format(self.criterio_percentual[1], "f"),
                  "versao": VERSAO_CRITERIO_PERCENTUAL},
            "excecao_aplicada": self.excecao_aplicada,
            "ajuste_teto": None if self.ajuste_teto is None else {
                "pelo_metodo": format(self.ajuste_teto[0], "f"),
                "adotado": format(self.ajuste_teto[1], "f")},
            "memoria": list(self.memoria),
        }


METODO_AUTOMATICO = "automatico"

# Versões das REGRAS de escolha do método, gravadas em
# `pesquisas_preco.versao_regras` na criação da pesquisa.
#
# * REGRAS_LEGADAS ("") — o automático escolhia média ou mediana pelo
#   coeficiente de variação. Pesquisas criadas assim continuam assim: o
#   método padrão mudar NÃO reprocessa pesquisa já feita (Banco de Preços,
#   15/10/2026).
# * REGRAS_MEDIA_PADRAO — o automático é a MÉDIA ARITMÉTICA SIMPLES dos
#   preços unitários selecionados. Mediana, CV e dispersão viram só
#   diagnóstico; discrepante gera alerta, nunca troca de método nem
#   exclusão automática.
REGRAS_LEGADAS = ""
REGRAS_MEDIA_PADRAO = "2026-10-15.media-aritmetica"


ROTULO_METODO = {"media": "média aritmética", "mediana": "mediana",
                 "menor": "menor preço"}


def _aplicar_metodo(metodo: str, e: Estatisticas) -> Decimal:
    if metodo == "media":
        return e.media
    if metodo == "menor":
        return e.menor
    return e.mediana


def _data_local(iso) -> str:
    """ISO em UTC → "17/10/2026 20:16" no horário de Brasília (UTC−3)."""
    from datetime import datetime, timedelta, timezone

    try:
        momento = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(timezone(timedelta(hours=-3))).strftime(
        "%d/%m/%Y %H:%M")


def chave_da_referencia(referencia) -> str:
    """Identidade estável de uma referência no item: fonte + id externo."""
    if isinstance(referencia, dict):
        return f"{referencia.get('fonte_id') or ''}:" \
               f"{referencia.get('id_externo') or ''}"
    return f"{referencia.fonte.id}:{referencia.id_externo}"


def estimar(cesta: Cesta, *, perfil: PerfilNormativo = PADRAO,
            metodo: str = METODO_AUTOMATICO,
            justificativa: str | None = None,
            regras: str = REGRAS_LEGADAS,
            criterio_percentual: tuple[Decimal, Decimal] | None = None,
            mantidas: dict | None = None
            ) -> Estimativa:
    """
    Forma o preço estimado a partir da cesta.

    `regras` diz qual política o AUTOMÁTICO segue (ver
    `REGRAS_MEDIA_PADRAO`): média aritmética simples nas pesquisas novas;
    média/mediana pelo coeficiente de variação nas criadas antes.

    Método pedido que o perfil não admite NÃO cai em outro em silêncio:
    a estimativa sai sem valor, INCOMPLETA, com o impedimento e os
    métodos admitidos na memória.

    `justificativa` é a EXCEÇÃO formal à regra dos três (perfil que
    admite, texto, fundamento e aprovação já conferidos por
    `cesta.registrar_excecao`). `criterio_percentual` é o par
    (elevado %, inexequível %) da cotação, quando configurado.
    """
    estatisticas = calcular(cesta.valores)
    memoria: list[str] = []

    if estatisticas is None:
        return Estimativa(
            valor_unitario=None, metodo=metodo, status="INCOMPLETO",
            estatisticas=None, cesta=cesta, perfil_id=perfil.id,
            criterio_percentual=criterio_percentual,
            memoria=["nenhuma referência comparável foi considerada — item "
                     "sem preço (não é preço zero)"])

    anomalias = detectar_anomalias(cesta.selecionadas, estatisticas)

    escolhido = metodo
    if metodo == METODO_AUTOMATICO and regras == REGRAS_MEDIA_PADRAO:
        escolhido = "media"
        memoria.append(
            "método padrão: média aritmética simples dos preços unitários "
            f"considerados (soma {brl(estatisticas.soma)} "
            f"÷ {estatisticas.quantidade}); mediana "
            f"{brl(estatisticas.mediana)}, desvio-padrão amostral "
            f"{brl(estatisticas.desvio_padrao)} e coeficiente de variação "
            f"{pct(estatisticas.coeficiente_variacao)} apenas como "
            "diagnóstico")
    elif metodo == METODO_AUTOMATICO:
        disperso = estatisticas.coeficiente_variacao > CV_DISPERSAO
        escolhido = "mediana" if disperso else "media"
        memoria.append(
            f"método escolhido automaticamente (regra anterior a "
            f"15/10/2026): {escolhido} — coeficiente de variação "
            f"{pct(estatisticas.coeficiente_variacao)} "
            f"({'série dispersa' if disperso else 'série homogênea'})")
    if escolhido not in perfil.metodos_permitidos:
        memoria.append(
            f"método '{escolhido}' não é admitido pelo perfil {perfil.nome}"
            f" — admitidos: {', '.join(perfil.metodos_permitidos)}. "
            "Nenhum outro método foi aplicado em seu lugar; escolha um "
            "método admitido e registre a decisão")
        return Estimativa(
            valor_unitario=None, metodo=escolhido, status="INCOMPLETO",
            estatisticas=estatisticas, cesta=cesta, anomalias=anomalias,
            memoria=memoria, perfil_id=perfil.id,
            criterio_percentual=criterio_percentual)

    valor = _aplicar_metodo(escolhido, estatisticas)
    memoria.append(
        f"{ROTULO_METODO.get(escolhido, escolhido)} de "
        f"{estatisticas.quantidade} referência(s) considerada(s) = "
        f"{brl(valor)} (valor exato {format(valor, 'f')}, arredondado ao "
        "centavo, metade para cima)")

    # Teto da mediana quando a estimativa se apoia SÓ em sistema oficial
    ajuste_teto = None
    if perfil.teto_da_mediana_em_sistema_oficial:
        tipos = {r.fonte.tipo for r in cesta.selecionadas}
        if tipos == {"sistema_oficial"} and valor > estatisticas.mediana:
            memoria.append(
                f"{perfil.nome}: estimativa apoiada exclusivamente em "
                "sistema oficial de preços não supera a mediana da "
                f"amostra — valor ajustado de {brl(valor)} para "
                f"{brl(estatisticas.mediana)}")
            ajuste_teto = (valor.quantize(CENTAVO, rounding=ROUND_HALF_UP),
                           estatisticas.mediana.quantize(
                               CENTAVO, rounding=ROUND_HALF_UP))
            valor = estatisticas.mediana

    valor = valor.quantize(CENTAVO, rounding=ROUND_HALF_UP)

    # Regra dos três — nunca fabricar a referência que falta
    suficiente = perfil.conclui_com(estatisticas.quantidade)
    excecao = False
    if suficiente:
        status = "CONCLUIDO"
    elif justificativa and perfil.admite_menos_com_justificativa:
        status = "CONCLUIDO"
        excecao = True
        memoria.append(
            f"EXCEÇÃO à regra dos {perfil.minimo_referencias}: concluída "
            f"com {estatisticas.quantidade} referência(s) considerada(s), "
            f"abaixo do mínimo do perfil {perfil.nome}, mediante "
            f"justificativa registrada: {justificativa}")
    else:
        status = "INCOMPLETO"
        if justificativa:
            memoria.append(
                f"o perfil {perfil.nome} não admite concluir com menos de "
                f"{perfil.minimo_referencias} referências; a justificativa "
                "foi registrada, mas não fecha o item")
        memoria.append(
            f"apenas {estatisticas.quantidade} referência(s) "
            f"considerada(s); o perfil {perfil.nome} exige "
            f"{perfil.minimo_referencias}. Amplie a consulta, tente outra "
            "fonte, informe o CATMAT/CATSER, registre cotação direta ou "
            "a exceção prevista no perfil — nenhum preço é fabricado para "
            "completar a cesta")

    # Revisão 02: "Manter preço" é a decisão sem texto sobre um atípico —
    # registrada (quem, quando) e reaplicada a cada recálculo. Mantido não
    # é pendência; continua sinalizado no relatório, com a decisão.
    mantidas = mantidas or {}
    mantidas_agora = [a for a in anomalias
                      if chave_da_referencia(a.referencia) in mantidas]
    pendentes = [a for a in anomalias if a not in mantidas_agora]
    if pendentes:
        memoria.append(
            f"{len(pendentes)} preço(s) atípico(s) sinalizado(s) para "
            "conferência; nenhum foi retirado do cálculo automaticamente")
    for anomalia in mantidas_agora:
        decisao = mantidas[chave_da_referencia(anomalia.referencia)] or {}
        # sem o identificador interno de quem decidiu (fica na trilha) e no
        # horário de Brasília (Revisão 02, D12)
        memoria.append(
            f"preço atípico de {brl(anomalia.valor)} mantido na cesta por "
            "decisão do servidor depois do alerta"
            + (f", em {_data_local(decisao.get('registrado_em'))}"
               if decisao.get("registrado_em") else ""))

    # Análise crítica pendente — só nas regras da média. Na regra antiga a
    # dispersão já levava à mediana; na nova, a média de uma cesta com
    # discrepante NÃO DECIDIDO é provisória: medido em 15/10/2026 na
    # planilha real de 210 itens, um único registro errado da fonte levou
    # a média de uma divisória de fichário a R$ 30.002,33 (planilha:
    # R$ 14,90). Nada é excluído aqui; o revisor exclui com motivo ou
    # mantém com justificativa (IN 65/2021, art. 6º, § 3º, onde aplicável).
    pendencias: list[str] = []
    if regras == REGRAS_MEDIA_PADRAO and escolhido == "media":
        if pendentes:
            pendencias.append(
                f"{len(pendentes)} preço(s) atípico(s) aguardam decisão: "
                "remover da cesta ou manter o preço")
        if not cv_aceito(estatisticas.coeficiente_variacao):
            pendencias.append(
                f"dispersão elevada (coeficiente de variação "
                f"{pct(estatisticas.coeficiente_variacao)} ≥ "
                f"{pct(CV_DISPERSAO, 0)}): a média pode não representar o "
                "mercado; examine a cesta antes de concluir")

    marcas: list[MarcaPercentual] = []
    if criterio_percentual is not None:
        elevado, inexequivel = criterio_percentual
        marcas = analise_percentual(cesta.valores, elevado_pct=elevado,
                                    inexequivel_pct=inexequivel)
        sinalizadas = [m for m in marcas if m.marca != "valido"]
        for marca in sinalizadas:
            rotulo = ("acima do limite de elevado"
                      if marca.marca == "elevado_sinalizado"
                      else "abaixo do limite de inexequível")
            percentual = format(marca.percentual, "f").replace(".", ",")
            memoria.append(
                f"critério percentual da cotação: {brl(marca.valor)} "
                f"representa {percentual}% da média dos outros preços "
                f"({brl(marca.base)}) — {rotulo} (+{elevado}% / "
                f"{inexequivel}%); sinalizado, não excluído")
        if sinalizadas:
            pendencias.append(
                f"{len(sinalizadas)} preço(s) sinalizado(s) pelo critério "
                "percentual da cotação aguardam decisão: retirar da cesta "
                "ou manter com justificativa")

    if pendencias:
        memoria.append("valor PROVISÓRIO até a análise crítica: "
                       + "; ".join(pendencias))

    return Estimativa(
        valor_unitario=valor, metodo=escolhido, status=status,
        estatisticas=estatisticas, cesta=cesta, anomalias=anomalias,
        memoria=memoria, perfil_id=perfil.id, pendencias=pendencias,
        marcas_percentuais=marcas, criterio_percentual=criterio_percentual,
        excecao_aplicada=excecao, ajuste_teto=ajuste_teto)
