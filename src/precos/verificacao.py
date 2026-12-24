"""
Verificação externa dos relatórios da pesquisa de preços.

Cada arquivo entregue leva um CÓDIGO (texto e QR) que aponta para a página
pública de conferência, e vira um registro permanente com o SHA-256 dos
bytes finais (migração 20261224010000).

    selar (na geração) ──► arquivar o original ──► registrar ──► entregar

A ordem é a garantia: nenhum arquivo com código sai sem registro. Se o
registro falha, o arquivo não é entregue. Na API quem gera é o worker, que
não tem credencial de servidor (ADR-010); por isso o registro acontece na
ENTREGA, na API. No Streamlit, que já opera com credencial de servidor, tudo
acontece no mesmo clique.

O que isto NÃO é: assinatura digital, ICP-Brasil ou certificação jurídica.
Prova que um arquivo é idêntico, byte a byte, ao que o sistema emitiu.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import secrets
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

_log = logging.getLogger("govconect.verificacao")

# Crockford: sem I, L, O e U — o que se confunde ao digitar do papel.
ALFABETO = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
TAMANHO = 16                       # 16 × 5 = 80 bits sorteados
URL_PADRAO = "https://govconect.com"
VARIAVEL_URL = "GOVCONECT_URL_PUBLICA"
BUCKET = "relatorios-emitidos"
LIMITE_BYTES = 50 * 1024 * 1024    # o mesmo do bucket e do CHECK da migração
NOME_DO_COMPROVANTE = "VERIFICACAO.txt"

MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "zip": "application/zip",
}

AVISO = ("Esta verificação confirma que o arquivo é o que o sistema emitiu. Não é "
         "assinatura digital nem certificação ICP-Brasil.")


class VerificacaoIndisponivel(RuntimeError):
    """O registro ou o arquivo não puderam ser gravados/lidos agora."""


class RegistroRecusado(RuntimeError):
    """O banco recusou a emissão (escopo, data ou código repetido)."""


# ---------------------------------------------------------------------------
# Código e endereço
# ---------------------------------------------------------------------------
def gerar_codigo() -> str:
    return "".join(secrets.choice(ALFABETO) for _ in range(TAMANHO))


def normalizar(texto: str) -> str | None:
    """O código como o banco guarda, a partir do que a pessoa digitou. None
    quando não tem a forma de um código."""
    bruto = str(texto or "")
    if len(bruto) > 64:
        return None
    limpo = "".join(c for c in bruto.upper() if c not in " -\t\u2010\u2011\u2013")
    limpo = limpo.replace("O", "0").replace("I", "1").replace("L", "1")
    if len(limpo) != TAMANHO or any(c not in ALFABETO for c in limpo):
        return None
    return limpo


def legivel(codigo: str) -> str:
    return "-".join(codigo[i:i + 4] for i in range(0, len(codigo), 4))


def url_publica(ambiente: dict | None = None) -> str:
    """A base do endereço impresso. https, salvo na máquina do desenvolvedor."""
    valor = str((os.environ if ambiente is None else ambiente).get(VARIAVEL_URL)
                or URL_PADRAO).strip().rstrip("/")
    partes = urlsplit(valor)
    local = partes.hostname in ("localhost", "127.0.0.1")
    if (not partes.hostname or partes.path or partes.query or partes.fragment
            or partes.username or partes.scheme not in ("https", "http")
            or (partes.scheme == "http" and not local)):
        raise ValueError(f"{VARIAVEL_URL} inválida: use https://dominio, sem caminho")
    return valor


@dataclass(frozen=True)
class Selo:
    """O que o documento imprime sobre si mesmo."""
    codigo: str
    base_url: str
    emitido_em: datetime

    @property
    def legivel(self) -> str:
        return legivel(self.codigo)

    @property
    def endereco(self) -> str:
        """Onde se digita o código."""
        return f"{self.base_url}/verificar"

    @property
    def url(self) -> str:
        return f"{self.base_url}/verificar/{self.codigo}"

    def qr_png(self) -> bytes:
        import segno

        saida = io.BytesIO()
        # Correção M (15%): aguenta impressão ruim e dobra. Borda de 4 módulos,
        # a mínima da norma: sem ela, leitor de celular falha.
        segno.make(self.url, error="m", micro=False).save(
            saida, kind="png", scale=10, border=4)
        return saida.getvalue()

    def links(self) -> dict[str, str]:
        """Texto impresso → URL, para o PDF cujo conversor descarta link."""
        return {self.legivel: self.url, self.endereco: self.url}


# ---------------------------------------------------------------------------
# A entrega: um ou mais arquivos selados, registrados juntos
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ArquivoSelado:
    codigo: str
    tipo: str
    formato: str
    hash_arquivo: str
    hash_decisorio: str
    tamanho_bytes: int
    nome_arquivo: str


@dataclass
class Entrega:
    """Criada antes de gerar; cada `selo()` é de um arquivo só."""
    pesquisa_id: str
    hash_decisorio: str
    base_url: str
    emitido_em: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    arquivos: list[ArquivoSelado] = field(default_factory=list)

    def selo(self) -> Selo:
        return Selo(gerar_codigo(), self.base_url, self.emitido_em)

    def incluir(self, selo: Selo, *, tipo: str, formato: str, conteudo: bytes,
                nome: str) -> None:
        self.arquivos.append(ArquivoSelado(
            codigo=selo.codigo, tipo=tipo, formato=formato,
            hash_arquivo=hashlib.sha256(conteudo).hexdigest(),
            hash_decisorio=self.hash_decisorio, tamanho_bytes=len(conteudo),
            nome_arquivo=nome[:255]))

    def para_json(self) -> str:
        return json.dumps({"pesquisa_id": self.pesquisa_id, "base_url": self.base_url,
                           "hash_decisorio": self.hash_decisorio,
                           "emitido_em": self.emitido_em.isoformat(),
                           "arquivos": [asdict(a) for a in self.arquivos]})

    @staticmethod
    def de_json(texto: str) -> "Entrega":
        d = json.loads(texto)
        return Entrega(pesquisa_id=d["pesquisa_id"], base_url=d["base_url"],
                       hash_decisorio=d["hash_decisorio"],
                       emitido_em=datetime.fromisoformat(d["emitido_em"]),
                       arquivos=[ArquivoSelado(**a) for a in d["arquivos"]])


def comprovante(entrega: Entrega, selo_do_pacote: Selo) -> bytes:
    """O `VERIFICACAO.txt` do pacote: um ZIP não tem onde imprimir QR."""
    linhas = ["GovConnect - Verificação de autenticidade", "",
              f"Pacote: {selo_do_pacote.legivel}", f"  {selo_do_pacote.url}", ""]
    for a in entrega.arquivos:
        linhas += [f"{a.nome_arquivo}: {legivel(a.codigo)}",
                   f"  {entrega.base_url}/verificar/{a.codigo}",
                   f"  SHA-256 {a.hash_arquivo}", ""]
    linhas += [AVISO, ""]
    return "\r\n".join(linhas).encode("utf-8")


def conteudos(entrega: Entrega, principal: bytes) -> list[tuple[ArquivoSelado, bytes]]:
    """
    Cada arquivo registrado com os seus bytes, a partir do que será entregue.
    As partes do pacote saem de DENTRO do ZIP — nada a transportar duas vezes —
    e cada uma é conferida contra o hash declarado.
    """
    por_hash = {hashlib.sha256(principal).hexdigest(): principal}
    if len(entrega.arquivos) > 1:
        with zipfile.ZipFile(io.BytesIO(principal)) as z:
            for info in z.infolist():
                if info.file_size > LIMITE_BYTES:
                    raise RegistroRecusado("parte do pacote acima do limite")
                dados = z.read(info)
                por_hash[hashlib.sha256(dados).hexdigest()] = dados
    saida = []
    for a in entrega.arquivos:
        dados = por_hash.get(a.hash_arquivo)
        if dados is None or len(dados) != a.tamanho_bytes:
            raise RegistroRecusado("arquivo não confere com o selo")
        saida.append((a, dados))
    if not saida:
        raise RegistroRecusado("entrega sem arquivos")
    return saida


# ---------------------------------------------------------------------------
# Servidor: a porta estreita da credencial
# ---------------------------------------------------------------------------
RPCS_DO_SERVIDOR = frozenset({"relatorio_registrar", "relatorio_consultar",
                              "relatorio_arquivo_publico"})


class ServidorDeVerificacao:
    """
    O único uso da credencial de servidor nesta funcionalidade: três RPCs e um
    bucket. Não tem `table()`, não aceita outro nome de RPC nem outro bucket.
    """

    def __init__(self, supabase_url: str, chave: str, *, transporte=None) -> None:
        import httpx

        if not (supabase_url and chave):
            raise VerificacaoIndisponivel("credencial de verificação não provisionada")
        self._base = supabase_url.rstrip("/")
        self._http = httpx.Client(
            timeout=httpx.Timeout(30.0, connect=5.0), transport=transporte,
            follow_redirects=False,
            headers={"apikey": chave, "Authorization": f"Bearer {chave}"})

    def __repr__(self) -> str:
        return "ServidorDeVerificacao(...)"

    def _pedir(self, metodo: str, caminho: str, **kw):
        import httpx

        try:
            return self._http.request(metodo, f"{self._base}{caminho}", **kw)
        except httpx.HTTPError as exc:
            _log.warning("verificacao_indisponivel tipo=%s", type(exc).__name__)
            raise VerificacaoIndisponivel("serviço indisponível") from None

    def rpc(self, nome: str, parametros: dict) -> list[dict]:
        if nome not in RPCS_DO_SERVIDOR:
            raise ValueError("RPC fora da lista da verificação")
        r = self._pedir("POST", f"/rest/v1/rpc/{nome}", json=parametros)
        if r.status_code == 200:
            return r.json() or []
        try:
            codigo = str(r.json().get("code") or "")
        except Exception:  # noqa: BLE001 — corpo que não é JSON
            codigo = ""
        _log.warning("verificacao_rpc nome=%s status=%s codigo=%s", nome, r.status_code, codigo)
        # Recusa do NEGÓCIO (a função levantou) x serviço fora do ar.
        if codigo in ("22023", "23505", "23514") or (
                codigo == "42501" and nome == "relatorio_registrar" and r.status_code == 403):
            raise RegistroRecusado("emissão recusada pelo registro")
        raise VerificacaoIndisponivel("registro indisponível")

    def guardar(self, caminho: str, conteudo: bytes, mimetype: str) -> None:
        r = self._pedir("POST", f"/storage/v1/object/{BUCKET}/{caminho}", content=conteudo,
                        headers={"Content-Type": mimetype, "x-upsert": "false",
                                 "Cache-Control": "no-store"})
        if r.status_code in (200, 201):
            return
        try:
            corpo = r.json()
        except Exception:  # noqa: BLE001
            corpo = {}
        if r.status_code == 409 or str(corpo.get("statusCode")) == "409":
            return      # o caminho é o hash do conteúdo: já existe = é o mesmo
        _log.warning("verificacao_storage status=%s", r.status_code)
        raise VerificacaoIndisponivel("armazenamento indisponível")

    def ler(self, caminho: str, hash_arquivo: str) -> bytes:
        """O original, conferido contra o hash do registro."""
        r = self._pedir("GET", f"/storage/v1/object/{BUCKET}/{caminho}")
        if r.status_code != 200:
            _log.warning("verificacao_storage_ler status=%s", r.status_code)
            raise VerificacaoIndisponivel("arquivo original indisponível")
        if hashlib.sha256(r.content).hexdigest() != hash_arquivo:
            _log.error("verificacao_hash_divergente")
            raise VerificacaoIndisponivel("arquivo original não confere com o registro")
        return r.content


def registrar_entrega(servidor: ServidorDeVerificacao, entrega: Entrega, principal: bytes, *,
                      tenant_id: str, emissor: str) -> list[dict]:
    """
    Arquiva os originais e registra a entrega inteira. Repetível: o mesmo
    conteúdo vai para o mesmo caminho, e o mesmo código com o mesmo hash
    devolve o registro que já existe.
    """
    partes = conteudos(entrega, principal)
    # O arquivo primeiro: registro sem original seria promessa sem prova. O
    # inverso (original sem registro) é só um objeto privado órfão.
    for a, dados in partes:
        servidor.guardar(f"{tenant_id}/{entrega.pesquisa_id}/{a.hash_arquivo}.{a.formato}",
                         dados, MIME[a.formato])
    registros = servidor.rpc("relatorio_registrar", {
        "p_tenant": tenant_id, "p_pesquisa": entrega.pesquisa_id, "p_emissor": emissor,
        "p_emitido_em": entrega.emitido_em.isoformat(),
        "p_arquivos": [asdict(a) for a in entrega.arquivos]})
    if {r.get("codigo") for r in registros} != {a.codigo for a in entrega.arquivos}:
        raise VerificacaoIndisponivel("registro incompleto")
    return registros


# ---------------------------------------------------------------------------
# Selo nos documentos do gerador Markdown (relatório completo e resumido)
# ---------------------------------------------------------------------------
def selar_docx(docx: bytes, selo: Selo) -> bytes:
    """
    Acrescenta o bloco de verificação no fim e o código no rodapé de todas as
    páginas, com os estilos que o documento já tem.
    """
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt

    from .. import export

    doc = Document(io.BytesIO(docx))
    titulo = doc.add_paragraph()
    titulo.paragraph_format.keep_with_next = True
    corrida = titulo.add_run("Verificação de autenticidade")
    corrida.bold = True
    figura = doc.add_paragraph()
    figura.alignment = WD_ALIGN_PARAGRAPH.LEFT
    figura.paragraph_format.keep_with_next = True
    figura.add_run().add_picture(io.BytesIO(selo.qr_png()), width=Cm(3))
    texto = doc.add_paragraph()
    texto.alignment = WD_ALIGN_PARAGRAPH.LEFT
    texto.add_run("Código: ")
    texto.add_run(selo.legivel).bold = True
    texto.add_run("\nLeia o QR Code ou digite o código em ")
    export._docx_hyperlink(texto, selo.url, selo.endereco)  # noqa: SLF001
    texto.add_run(f"\n{AVISO}")
    vistos = set()
    for secao in doc.sections:
        rodapes = [secao.footer]
        if secao.different_first_page_header_footer:
            rodapes.append(secao.first_page_footer)
        for rodape in rodapes:
            if rodape.is_linked_to_previous and id(rodape.part) in vistos:
                continue
            vistos.add(id(rodape.part))
            p = rodape.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(f"Verificação: {selo.legivel} · {selo.endereco}")
            r.font.size = Pt(7)
    saida = io.BytesIO()
    doc.save(saida)
    return saida.getvalue()
