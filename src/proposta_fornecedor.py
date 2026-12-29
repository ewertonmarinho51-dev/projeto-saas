"""
A proposta do fornecedor: planilha de preços e cópia para o relatório.

**Planilha.** O órgão entrega um XLSX em que só o preço é editável. A
proteção do Excel é comodidade, não segurança: qualquer um a retira. Por
isso a volta é conferida AQUI contra o convite, linha a linha, pelo código
do item — nunca pela posição nem pela descrição. Fórmula é recusada: o
arquivo guarda um resultado que ninguém recalculou.

**Cópia.** Anexar a proposta ao relatório produz uma CÓPIA, com folha que
diz de quem é, o protocolo e o SHA-256 do original. Juntar PDFs quebra a
assinatura digital que houver: o original continua guardado à parte, e a
folha diz isso.

O que roda no processo isolado (`arquivo_isolado`) importa as bibliotecas
dentro da função: este módulo também é carregado no filho.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from decimal import Decimal, InvalidOperation

from .arquivo_seguro import ArquivoRecusado, celula_segura

LIMITE_DA_PLANILHA = 1024 * 1024
MAX_PROPOSTAS = 10
MAX_PAGINAS_DAS_PROPOSTAS = 400
CABECALHO = ("Item", "Descrição", "Unidade", "Quantidade", "Preço unitário (R$)",
             "Código do item (não altere)")
_LINHA_DO_CABECALHO = 4
_COLUNA_DO_PRECO = 4
_FORMULA = re.compile(rb"<(?:\w+:)?f[\s/>]")
_BR = re.compile(r"(\d+|\d{1,3}(\.\d{3})+),\d{1,4}")
_PONTO = re.compile(r"\d{1,9}(\.(\d{1,2}|\d{4}))?")
_MAXIMO = Decimal("1000000000")


# ---------------------------------------------------------------------------
# Planilha
# ---------------------------------------------------------------------------
def _quantidade(valor) -> str:
    if valor in (None, ""):
        return ""
    texto = format(Decimal(str(valor)), "f")
    return (texto.rstrip("0").rstrip(".") if "." in texto else texto).replace(".", ",")


def _linha_do_item(item: dict) -> tuple[str, ...]:
    """As células que o fornecedor não pode mudar, como texto."""
    return tuple(str(celula_segura(v)) for v in (
        "" if item.get("numero") is None else str(item["numero"]),
        str(item.get("descricao") or ""), str(item.get("unidade") or ""),
        _quantidade(item.get("quantidade"))))


def gerar_planilha(orgao: str, solicitacao: str, itens: list[dict]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Protection
    from openpyxl.worksheet.datavalidation import DataValidation

    livro = Workbook()
    folha = livro.active
    folha.title = "Proposta"
    folha["A1"] = celula_segura(f"Pedido de cotação: {orgao}")
    folha["A1"].font = Font(bold=True, size=13)
    folha["A2"] = celula_segura(solicitacao)
    folha["A3"] = ("Preencha só a coluna de preço, sem fórmula. Deixe em branco o que não vai cotar.")
    for coluna, titulo in enumerate(CABECALHO, start=1):
        celula = folha.cell(_LINHA_DO_CABECALHO, coluna, titulo)
        celula.font = Font(bold=True)
        celula.alignment = Alignment(wrap_text=True, vertical="center")
    for linha, item in enumerate(itens, start=_LINHA_DO_CABECALHO + 1):
        for coluna, valor in enumerate((*_linha_do_item(item), None, str(item["id"])), start=1):
            celula = folha.cell(linha, coluna, valor)
            celula.alignment = Alignment(wrap_text=True, vertical="top")
        preco = folha.cell(linha, _COLUNA_DO_PRECO + 1)
        preco.protection = Protection(locked=False)
        preco.number_format = "#,##0.00##"
        preco.fill = PatternFill("solid", fgColor="FFF8E1")
    ultima = _LINHA_DO_CABECALHO + len(itens)
    regra = DataValidation(type="decimal", operator="between", formula1="0.0001", formula2="999999999",
                           allow_blank=True, showErrorMessage=True, errorTitle="Preço inválido",
                           error="Digite um número maior que zero.")
    folha.add_data_validation(regra)
    regra.add(f"E{_LINHA_DO_CABECALHO + 1}:E{ultima}")
    for letra, largura in zip("ABCDEF", (7, 60, 14, 13, 20, 40)):
        folha.column_dimensions[letra].width = largura
    folha.freeze_panes = f"A{_LINHA_DO_CABECALHO + 1}"
    folha.protection.sheet = True
    folha.protection.formatColumns = False
    livro.security.lockStructure = True
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


def ler_planilha(dados: bytes) -> list[tuple[int, list]]:
    """No processo ISOLADO: uma aba, sem fórmula, como `[(linha, valores)]`."""
    from .arquivo_seguro import conferir_xlsx, ler_abas

    if len(dados) > LIMITE_DA_PLANILHA:
        raise ArquivoRecusado("A planilha passa de 1 MB. Use o modelo baixado nesta página.")
    conferir_xlsx(dados)
    with zipfile.ZipFile(io.BytesIO(dados)) as pacote:
        for nome in pacote.namelist():
            if "/worksheets/" in f"/{nome.lower()}" and nome.lower().endswith(".xml") \
                    and _FORMULA.search(pacote.read(nome).replace(b"\x00", b"")):
                raise ArquivoRecusado("A planilha tem fórmula. Digite só os valores e envie de novo.")
    abas = ler_abas(dados)
    if len(abas) != 1:
        raise ArquivoRecusado("A planilha deve ter uma aba só. Use o modelo baixado nesta página.")
    return abas[0]


def _preco(valor) -> Decimal | None:
    """Decimal exato, ou `None` se não der para saber o que foi escrito."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float, str)):
        return None
    texto = re.sub(r"^\s*R\$", "", valor).strip() if isinstance(valor, str) else repr(valor)
    if isinstance(valor, str):
        if _BR.fullmatch(texto):
            texto = texto.replace(".", "").replace(",", ".")
        elif not _PONTO.fullmatch(texto):
            return None                       # "1.234": mil ou um? não se adivinha
    try:
        numero = Decimal(texto)
    except InvalidOperation:
        return None
    if not numero.is_finite() or numero.as_tuple().exponent < -4 or not 0 < numero < _MAXIMO:
        return None
    return numero


def conferir_planilha(linhas: list[tuple[int, list]], itens: list[dict]) -> dict:
    """
    O que a planilha diz, item a item, contra o convite. Não grava nada: é a
    prévia que o fornecedor confirma.
    """
    esperados = {str(i["id"]): i for i in itens}
    precos: list[dict] = []
    erros: list[dict] = []
    vistos: set[str] = set()

    def erro(linha: int, mensagem: str, item: dict | None = None) -> None:
        erros.append({"linha": linha, "numero": (item or {}).get("numero"),
                      "item_id": str(item["id"]) if item else None, "mensagem": mensagem})

    def texto(valor) -> str:
        if isinstance(valor, float) and valor.is_integer():
            valor = int(valor)
        return "" if valor is None else str(valor).strip()

    cabecalho = next((v for n, v in linhas if n == _LINHA_DO_CABECALHO), [])
    if tuple(texto(v) for v in cabecalho) != CABECALHO:
        raise ArquivoRecusado("A planilha não é o modelo deste pedido. Baixe o modelo de novo.")
    for numero, valores in linhas:
        if numero <= _LINHA_DO_CABECALHO or not valores:
            continue
        valores = [*valores, *[None] * (len(CABECALHO) - len(valores))]
        codigo = texto(valores[5]).lower()
        item = esperados.get(codigo)
        if len(valores) > len(CABECALHO):
            erro(numero, "Há conteúdo fora das colunas do modelo.", item)
        elif item is None:
            erro(numero, "O código do item não é deste pedido.")
        elif codigo in vistos:
            erro(numero, "O item aparece mais de uma vez.", item)
        else:
            vistos.add(codigo)
            if tuple(texto(v) for v in valores[:4]) != tuple(v.strip() for v in _linha_do_item(item)):
                erro(numero, "A descrição, a unidade ou a quantidade foi alterada. Baixe o modelo de novo.", item)
                continue
            bruto = valores[_COLUNA_DO_PRECO]
            if texto(bruto) == "":
                continue
            preco = _preco(bruto)
            if preco is None:
                erro(numero, "Preço inválido. Use um número maior que zero, com até quatro casas.", item)
            else:
                precos.append({"item_id": codigo, "valor_unitario": format(preco, "f")})
    faltam = [i for k, i in esperados.items() if k not in vistos]
    for item in faltam:
        erro(0, "O item não está na planilha.", item)
    cotados = {p["item_id"] for p in precos}
    com_erro = {e["item_id"] for e in erros}
    return {"precos": precos, "erros": erros[:300],
            "nao_cotados": [str(i["id"]) for k, i in esperados.items()
                            if k in vistos and k not in cotados and str(i["id"]) not in com_erro]}


# ---------------------------------------------------------------------------
# Cópia anexada ao relatório
# ---------------------------------------------------------------------------
def empacotar(relatorio: bytes, propostas: list[dict]) -> bytes:
    """Entrada do processo isolado: relatório, propostas e as identificações."""
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_STORED) as z:
        z.writestr("relatorio.pdf", relatorio)
        z.writestr("propostas.json", json.dumps([
            {k: str(p[k]) for k in ("fornecedor", "cnpj", "protocolo", "recebida_em", "sha256")}
            for p in propostas], ensure_ascii=False))
        for i, p in enumerate(propostas):
            z.writestr(f"{i}.pdf", p["conteudo"])
    return saida.getvalue()


def compilar(pacote: bytes) -> bytes:
    """No processo ISOLADO: relatório + (folha de identificação + proposta) × N."""
    import pymupdf

    with zipfile.ZipFile(io.BytesIO(pacote)) as z:
        identificacoes = json.loads(z.read("propostas.json"))
        saida = pymupdf.open(stream=z.read("relatorio.pdf"), filetype="pdf")
        paginas = 0
        for i, p in enumerate(identificacoes):
            anexo = pymupdf.open(stream=z.read(f"{i}.pdf"), filetype="pdf")
            paginas += anexo.page_count
            if paginas > MAX_PAGINAS_DAS_PROPOSTAS:
                raise ArquivoRecusado("As propostas têm páginas demais para anexar.")
            folha = saida.new_page(width=595, height=842)
            folha.insert_text((56, 90), f"Anexo {i + 1}: proposta do fornecedor", fontsize=16, fontname="hebo")
            folha.insert_textbox((56, 120, 539, 700), "\n".join((
                f"Fornecedor: {p['fornecedor']}", f"CNPJ: {p['cnpj']}", f"Protocolo: {p['protocolo']}",
                f"Recebida em: {p['recebida_em']}", f"Páginas: {anexo.page_count}",
                f"SHA-256 do original: {p['sha256']}", "",
                "Cópia para leitura. O sistema não verificou a assinatura desta proposta. Se ela for",
                "digital, só pode ser conferida no arquivo original, guardado pelo órgão com o código acima.",
            )), fontsize=10, fontname="helv", lineheight=1.6)
            saida.insert_pdf(anexo)
        return saida.tobytes(garbage=3, deflate=True)
