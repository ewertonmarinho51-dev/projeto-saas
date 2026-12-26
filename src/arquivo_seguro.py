"""
A barreira de todo arquivo recebido de fora: tipo real, conteúdo ativo e
tamanho, ANTES de qualquer biblioteca abrir o arquivo.

A extensão e o `Content-Type` são palavra de quem envia; aqui só vale o
que os bytes dizem. Um OOXML (.xlsx, .docx) é um ZIP, e é nele que moram
os ataques: a bomba de descompressão, a macro renomeada para .xlsx, o
modelo remoto, a entidade XML. PDF e imagem de fornecedor passam por
`conferir_anexo`.

As mensagens de `ArquivoRecusado` são escritas para quem enviou e nunca
repetem conteúdo do arquivo nem texto de exceção de biblioteca.

Este módulo só importa a biblioteca padrão no topo: é carregado no
processo filho de `arquivo_isolado`, que precisa subir rápido.
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile

MAX_ENTRADAS = 2_000
MAX_DESCOMPACTADO = 100 * 1024 * 1024
MAX_COLUNAS = 256
MAX_LINHAS = 20_000            # linhas com dado, somadas as abas
MAX_POSICAO = 50_000           # última linha com dado de cada aba
MAX_ABAS = 60
MAX_TEXTO = 20_000_000         # caracteres extraídos
MAX_PAGINAS = 3_000
MAX_PIXELS = 25_000_000

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_TIPO_XLSX = b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_TIPO_DOCX = b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"

_MACRO = re.compile(r"(vbaproject|vbadata|activex/|macrosheets/|dialogsheets/|"
                    r"attachedtoolbars|customui/)", re.I)
_EMBUTIDO = re.compile(r"(^|/)embeddings/", re.I)
_VINCULO_XLSX = re.compile(r"(^|/)(externallinks/|connections\.xml$|querytables/)", re.I)
_RELACAO = re.compile(rb"<(?:\w+:)?Relationship\b[^>]*>", re.I)
_EXTERNA = re.compile(rb"TargetMode\s*=\s*[\"']External[\"']", re.I)
_TIPO_DA_RELACAO = re.compile(rb"\bType\s*=\s*[\"'][^\"']*/([A-Za-z]+)[\"']")
_FORMULA_PERIGOSA = re.compile(
    rb"<(?:\w+:)?f\b[^>]*>[^<]*(?:"
    rb"\b(?:_xlfn\.)?WEBSERVICE\s*\(|\bCALL\s*\(|\bREGISTER(?:\.ID)?\s*\(|"
    rb"\bEXEC\s*\(|\bRTD\s*\(|\bDDE(?:AUTO)?\s*\(|"
    rb"\b(?:cmd|powershell|mshta|rundll32|msexcel)(?:\.exe)?\s*\|)", re.I)
_PDF_ATIVO = re.compile(
    rb"/(?:JavaScript|JS|Launch|EmbeddedFiles?|RichMedia|XFA|SubmitForm|ImportData)\b")
_INICIO_DE_FORMULA = ("=", "+", "-", "@", "\t", "\r")


class ArquivoRecusado(Exception):
    """Arquivo recusado. A mensagem é segura para mostrar a quem enviou."""


def celula_segura(valor):
    """
    Texto que a planilha leria como FÓRMULA vira texto literal (SEC-03).

    O openpyxl grava como fórmula toda string que começa com "="; descrição,
    órgão, fornecedor e nome de arquivo vêm de fora. O apóstrofo inicial é a
    marca de texto do próprio Excel. Número continua número.
    """
    if isinstance(valor, str) and valor.startswith(_INICIO_DE_FORMULA):
        return "'" + valor
    return valor


# ---------------------------------------------------------------------------
# OOXML
# ---------------------------------------------------------------------------
def _abrir_zip(dados: bytes, formato: str) -> zipfile.ZipFile:
    if dados.startswith(_OLE):
        raise ArquivoRecusado(
            f"O arquivo é do formato antigo do Office ou está protegido por "
            f"senha. Salve como {formato}, sem senha, e envie de novo.")
    if not dados.startswith(b"PK\x03\x04"):
        raise ArquivoRecusado(f"O arquivo não é um {formato} válido.")
    try:
        pacote = zipfile.ZipFile(io.BytesIO(dados))
        entradas = pacote.infolist()
    except Exception:  # noqa: BLE001 — ZIP malformado
        raise ArquivoRecusado(f"O arquivo não é um {formato} válido.") from None
    if len(entradas) > MAX_ENTRADAS:
        raise ArquivoRecusado("O arquivo tem partes internas demais e foi recusado.")
    vistos: set[str] = set()
    total = 0
    for e in entradas:
        nome = e.filename.replace("\\", "/")
        if (nome.startswith("/") or ".." in nome.split("/") or "\x00" in nome
                or ":" in nome):
            raise ArquivoRecusado("O arquivo tem estrutura interna inválida e foi recusado.")
        chave = posixpath.normpath(nome).lower()
        if chave in vistos:
            raise ArquivoRecusado("O arquivo tem estrutura interna inválida e foi recusado.")
        vistos.add(chave)
        if e.flag_bits & 0x1:
            raise ArquivoRecusado("O arquivo está protegido por senha. Retire a senha e envie de novo.")
        # O `zipfile` nunca entrega mais que o tamanho declarado: somar o
        # declarado limita de verdade o que será descompactado.
        total += e.file_size
        if total > MAX_DESCOMPACTADO:
            raise ArquivoRecusado(
                "O conteúdo do arquivo é grande demais depois de aberto. Divida o arquivo.")
    return pacote


def _partes_xml(pacote: zipfile.ZipFile):
    for e in pacote.infolist():
        if e.filename.lower().endswith((".xml", ".rels", ".vml")):
            try:
                yield e.filename.replace("\\", "/"), pacote.read(e)
            except Exception:  # noqa: BLE001 — CRC, compressão desconhecida
                raise ArquivoRecusado("O arquivo está corrompido.") from None


def _conferir_ooxml(dados: bytes, formato: str, tipo_principal: bytes, *,
                    planilha: bool, estrito: bool) -> None:
    with _abrir_zip(dados, formato) as pacote:
        nomes = [e.filename.replace("\\", "/") for e in pacote.infolist()]
        if any(_MACRO.search(n) for n in nomes):
            raise ArquivoRecusado(
                f"O arquivo contém macro ou controle ativo. Salve uma cópia como {formato} "
                "sem macros e envie de novo.")
        if (planilha or estrito) and any(_EMBUTIDO.search(n) for n in nomes):
            raise ArquivoRecusado("O arquivo contém objeto embutido. Retire o objeto e envie de novo.")
        if planilha and any(_VINCULO_XLSX.search(n) for n in nomes):
            raise ArquivoRecusado(
                "A planilha tem vínculo com outro arquivo ou fonte externa. Copie e cole só os "
                "valores em uma planilha nova e envie de novo.")
        tem_tipos = False
        for nome, xml in _partes_xml(pacote):
            # UTF-16 esconderia o DOCTYPE de uma busca em bytes.
            plano = xml.replace(b"\x00", b"")
            if b"<!DOCTYPE" in plano or b"<!ENTITY" in plano:
                raise ArquivoRecusado("O arquivo tem estrutura interna inválida e foi recusado.")
            if nome.lower() == "[content_types].xml":
                tem_tipos = True
                if b"macroenabled" in plano.lower():
                    raise ArquivoRecusado(
                        f"O arquivo contém macro ou controle ativo. Salve uma cópia como {formato} "
                        "sem macros e envie de novo.")
                if tipo_principal not in plano:
                    raise ArquivoRecusado(f"O arquivo não é um {formato} válido.")
            elif nome.lower().endswith(".rels"):
                for relacao in _RELACAO.findall(plano):
                    if not _EXTERNA.search(relacao):
                        continue
                    tipo = _TIPO_DA_RELACAO.search(relacao)
                    tipo_rel = tipo.group(1).lower() if tipo else b""
                    # Link clicável é dado; imagem vinculada só incomoda
                    # quem vai RENDERIZAR (o LibreOffice buscaria a URL).
                    if tipo_rel == b"hyperlink" or (
                            tipo_rel == b"image" and not planilha and not estrito):
                        continue
                    raise ArquivoRecusado(
                        "O arquivo busca conteúdo em endereço externo. Retire o vínculo e envie de novo.")
            elif planilha and "/worksheets/" in f"/{nome.lower()}" and _FORMULA_PERIGOSA.search(plano):
                raise ArquivoRecusado(
                    "A planilha tem fórmula que acessa programa ou endereço externo. Cole só os "
                    "valores e envie de novo.")
        if not tem_tipos:
            raise ArquivoRecusado(f"O arquivo não é um {formato} válido.")


def conferir_xlsx(dados: bytes) -> None:
    _conferir_ooxml(dados, "Excel (.xlsx)", _TIPO_XLSX, planilha=True, estrito=True)


def conferir_docx(dados: bytes, *, estrito: bool = False) -> None:
    """`estrito` para o arquivo que será RENDERIZADO, não só lido."""
    _conferir_ooxml(dados, "Word (.docx)", _TIPO_DOCX, planilha=False, estrito=estrito)


# ---------------------------------------------------------------------------
# PDF e anexo de fornecedor
# ---------------------------------------------------------------------------
def conferir_pdf(dados: bytes) -> None:
    # A norma admite lixo antes do cabeçalho; aqui, não: é o truque do
    # arquivo que é duas coisas ao mesmo tempo.
    if not dados.startswith(b"%PDF-"):
        raise ArquivoRecusado("O arquivo não é um PDF válido.")


def conferir_anexo(nome: str, dados: bytes, limite: int = 10 * 1024 * 1024) -> str:
    """
    O anexo de quem NÃO tem conta (proposta do fornecedor): PDF, PNG ou
    JPEG, sem conteúdo ativo. Devolve o tipo pelo conteúdo, que é o que
    se grava e se serve — nunca o que o remetente declarou.
    """
    if not dados:
        raise ArquivoRecusado("O arquivo está vazio.")
    if len(dados) > limite:
        raise ArquivoRecusado(f"O arquivo passa de {limite // (1024 * 1024)} MB.")
    extensao = nome.rsplit(".", 1)[-1].lower() if "." in nome else ""
    if dados.startswith(b"%PDF-") and extensao == "pdf":
        _conferir_pdf_passivo(dados)
        return "application/pdf"
    if dados.startswith(b"\x89PNG\r\n\x1a\n") and extensao == "png":
        return "image/png"
    if dados.startswith(b"\xff\xd8\xff") and extensao in ("jpg", "jpeg"):
        return "image/jpeg"
    raise ArquivoRecusado("Envie a proposta em PDF, PNG ou JPEG.")


def _conferir_pdf_passivo(dados: bytes) -> None:
    """
    Procura ação e arquivo embutido em TODOS os objetos — os comprimidos
    também, que a busca nos bytes crus não vê — com os nomes já
    decodificados (`/J#61vaScript` é `/JavaScript`).
    """
    import pymupdf

    ativo = ArquivoRecusado("O PDF contém script, ação automática ou arquivo embutido. "
                            "Gere um PDF simples (Imprimir → Salvar como PDF) e envie de novo.")
    try:
        doc = pymupdf.open(stream=dados, filetype="pdf")
    except Exception:  # noqa: BLE001
        raise ArquivoRecusado("O PDF está corrompido.") from None
    with doc:
        if doc.needs_pass:
            raise ArquivoRecusado("O PDF está protegido por senha. Retire a senha e envie de novo.")
        if not 0 < doc.page_count <= MAX_PAGINAS or doc.xref_length() > 200_000:
            raise ArquivoRecusado("O PDF está vazio ou é grande demais.")
        for xref in range(1, doc.xref_length()):
            try:
                objeto = doc.xref_object(xref, compressed=True)
            except Exception:  # noqa: BLE001 — objeto livre ou quebrado
                continue
            nomes = re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), objeto)
            if _PDF_ATIVO.search(nomes.encode("latin-1", "replace")):
                raise ativo


# ---------------------------------------------------------------------------
# Leituras (rodam no processo filho de `arquivo_isolado`)
# ---------------------------------------------------------------------------
def ler_abas(dados: bytes) -> list[list[tuple[int, list]]]:
    """Cada aba como `[(nº da linha, valores)]`, só as linhas com dado."""
    conferir_xlsx(dados)
    from openpyxl import load_workbook

    try:
        livro = load_workbook(io.BytesIO(dados), data_only=True, read_only=True,
                              keep_links=False)
        folhas = livro.worksheets
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001
        raise ArquivoRecusado("Não foi possível ler a planilha. Envie um Excel (.xlsx) válido.") from None
    if len(folhas) > MAX_ABAS:
        raise ArquivoRecusado(f"A planilha tem mais de {MAX_ABAS} abas.")
    abas, linhas_total, texto_total = [], 0, 0
    for folha in folhas:
        # A dimensão declarada é do arquivo, não do conteúdo: um `XFD1048576`
        # falso faria cada linha nascer com 16 mil células vazias.
        folha.reset_dimensions()
        aba: list[tuple[int, list]] = []
        for numero, linha in enumerate(folha.iter_rows(values_only=True), start=1):
            valores = list(linha)
            while valores and valores[-1] in (None, ""):
                valores.pop()
            if not valores:
                continue
            if numero > MAX_POSICAO:
                raise ArquivoRecusado(f"A planilha tem dado depois da linha {MAX_POSICAO}. Divida o arquivo.")
            if len(valores) > MAX_COLUNAS:
                raise ArquivoRecusado(f"A planilha tem mais de {MAX_COLUNAS} colunas.")
            linhas_total += 1
            texto_total += sum(len(v) for v in valores if isinstance(v, str))
            if linhas_total > MAX_LINHAS:
                raise ArquivoRecusado(f"A planilha tem mais de {MAX_LINHAS} linhas com dados. Divida o arquivo.")
            if texto_total > MAX_TEXTO:
                raise ArquivoRecusado("A planilha tem texto demais. Divida o arquivo.")
            aba.append((numero, valores))
        # A linha em branco do fim conta no diagnóstico ("N em branco"), mas
        # a planilha formatada até a última linha do Excel não.
        if aba and aba[-1][0] < numero <= MAX_POSICAO:
            aba.append((numero, []))
        abas.append(aba)
    return abas


def _juntar(partes, separador: str = "\n") -> str:
    saida, total = [], 0
    for parte in partes:
        total += len(parte)
        if total > MAX_TEXTO:
            raise ArquivoRecusado("O arquivo tem texto demais. Divida o arquivo.")
        saida.append(parte)
    return separador.join(saida)


def ler_texto_pdf(dados: bytes) -> str:
    conferir_pdf(dados)
    from pypdf import PdfReader

    leitor = PdfReader(io.BytesIO(dados))
    if len(leitor.pages) > MAX_PAGINAS:
        raise ArquivoRecusado(f"O PDF tem mais de {MAX_PAGINAS} páginas. Divida o arquivo.")
    return _juntar(p.extract_text() or "" for p in leitor.pages)


def ler_texto_docx(dados: bytes) -> str:
    conferir_docx(dados)
    from docx import Document

    documento = Document(io.BytesIO(dados))

    def partes():
        for p in documento.paragraphs:
            yield p.text
        for tabela in documento.tables:
            for linha in tabela.rows:
                yield " | ".join(c.text for c in linha.cells)

    return _juntar(partes())


def ler_paginas_pdf(dados: bytes) -> list[str]:
    """Texto por página pelo PyMuPDF (o leitor das demandas)."""
    conferir_pdf(dados)
    import pymupdf

    with pymupdf.open(stream=io.BytesIO(dados), filetype="pdf") as doc:
        if doc.page_count > MAX_PAGINAS:
            raise ArquivoRecusado(f"O PDF tem mais de {MAX_PAGINAS} páginas. Divida o arquivo.")
        paginas = [pagina.get_text() for pagina in doc]
    _juntar(paginas)
    return paginas


def primeira_pagina(dados: bytes, dpi: int) -> tuple[int, int, bytes]:
    """`(largura, altura, RGB)` da 1ª página, com teto de pixels."""
    conferir_pdf(dados)
    import pymupdf

    with pymupdf.open(stream=dados, filetype="pdf") as doc:
        if doc.page_count == 0:
            raise ArquivoRecusado("O documento-modelo não tem páginas.")
        pagina = doc.load_page(0)
        area = pagina.rect.width * pagina.rect.height * (dpi / 72) ** 2
        if not 0 < area <= MAX_PIXELS:
            raise ArquivoRecusado("A página do documento-modelo é grande demais. Use A4.")
        pix = pagina.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        return pix.width, pix.height, bytes(pix.samples)
