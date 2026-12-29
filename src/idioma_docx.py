"""O Word gerado sai em português do Brasil.

O modelo padrão da python-docx declara `en-US`: o Word e o editor abriam o
documento em inglês e sublinhavam o texto inteiro como erro de ortografia.
"""

from __future__ import annotations

IDIOMA = "pt-BR"


def declarar(doc) -> None:
    """Marca o idioma nos padrões do documento, herdados por todos os estilos."""
    from docx.oxml.ns import qn

    for lang in doc.styles.element.iter(qn("w:lang")):
        lang.set(qn("w:val"), IDIOMA)
