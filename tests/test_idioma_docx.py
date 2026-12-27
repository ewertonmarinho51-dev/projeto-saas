"""Todo Word gerado declara português: em inglês, o corretor marca tudo."""

import re

from src import export
from src.precos import documento_cotacao


def _idiomas(doc):
    return re.findall(r'<w:lang w:val="([^"]+)"', doc.styles.element.xml)


def test_documento_da_fase_preparatoria_sai_em_portugues():
    assert set(_idiomas(export._docx_novo())) == {"pt-BR"}  # noqa: SLF001


def test_relatorio_de_cotacao_sai_em_portugues():
    for paisagem in (True, False):
        doc = documento_cotacao.Documento(paisagem=paisagem).doc
        assert set(_idiomas(doc)) == {"pt-BR"}
