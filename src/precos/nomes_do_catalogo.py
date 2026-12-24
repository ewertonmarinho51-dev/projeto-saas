"""
O grupo do catálogo oficial para o nome que o comércio usa — flag
`precos_grupo_por_nome`.

`catalogo.pdms_para` escolhe o grupo pelo nome do PDM. Quando o catálogo
chama o produto por outro nome, vinha um grupo alheio (medido em
24/12/2026, lote de desenvolvimento de 105 itens):

* "PAPEL SULFITE A4"        → PAPEL IMPRESSÃO LIVRO, não PAPEL PARA
  IMPRESSÃO FORMATADO (2.624 compras no ano);
* "PASTA SUSPENSA", "PASTA AZ" → PASTA (massa de trena), não PASTA ARQUIVO
  (5.901 compras);
* "MARCADOR PARA QUADRO BRANCO" → MARCADOR COMBUSTÍVEL.

A tabela só diz ONDE procurar. O que é comparável continua decidido depois,
pelas mesmas barreiras de atributo, unidade e embalagem. Só entra nome
inequívoco: na dúvida não há regra, e a escolha segue a de sempre.

Só vale JUNTO com `precos_atributo_provado` (`cotacoes._fontes_padrao`): no
grupo certo há muito mais oferta parecida, e sem a prova a cesta de "papel
madeira" juntou folha e bobina na mesma medição.
"""

from __future__ import annotations

import re

# (começo do nome, o que mais o nome precisa ter, o que não pode ter, grupos)
# Código e nome do PDM conferidos no catálogo em 24/12/2026; se o código
# deixar de ter esse nome, a regra é ignorada (`grupos`).
_FORMATADO = ("19746", "PAPEL PARA IMPRESSÃO FORMATADO")
_PASTA = ("20", "PASTA ARQUIVO")
_FITA = ("18071", "FITA ADESIVA")
_REGRAS: tuple[tuple[str, str, str, tuple[tuple[str, str], ...]], ...] = (
    (r"(?:RESMA|PAPEL)\b", r"\bSULFITE|\b(?:A3|A4|A5)\b.*\bRECICLADO|\bRECICLADO.*\b(?:A3|A4)\b"
     r"|^(?:RESMA (?:DE )?)?PAPEL (?:A3|A4)\b", r"ROLO|BOBINA|PLOTTER|FOTOGRAF|CARBONO|ADESIV",
     (_FORMATADO,)),
    (r"(?:CANETA|MARCADOR|PINCEL|MARCA)\b", r"\bMARCA[ -]?TEXTO|\bMARCADOR (?:DE |PARA )?TEXTO", r"",
     (("18075", "CANETA MARCA-TEXTO"),)),
    (r"(?:CANETA|MARCADOR|PINCEL)\b", r"\bQUADRO (?:BRANCO|MAGNETICO)", r"",
     (("10736", "PINCEL QUADRO BRANCO / MAGNÉTICO"),)),
    (r"BATERIA\b", r"\b9 ?V\b|\bALCALINA|\bLITIO|\bCR ?-?\d{4}", r"(?<!NAO )\bRECARREGAVEL|NOTEBOOK|CELULAR",
     (("3479", "BATERIA NÃO RECARREGÁVEL"),)),
    (r"(?:PRENDEDOR|BINDER|GRAMPOMOL)\b", r"\bBINDER|\bGRAMPOMOL|PRENDEDOR (?:DE |PARA )?PAPEL", r"",
     (("107", "PRENDEDOR PAPEL"),)),
    (r"(?:BLOCO|PAPEL|NOTA)\b", r"^(?:BLOCO|NOTA|PAPEL (?:DE |PARA )?(?:RECADO|LEMBRETE)).*(?:AUTO.?ADESIV|POST.?IT|RECADO|LEMBRETE)",
     r"", (("34", "PAPEL RECADO AUTO-ADESIVO"),)),
    (r"PISTOLA\b", r"\bCOLA\b", r"", (("10792", "PISTOLA APLICADORA"),)),
    (r"PINCEL\b", r"\bARTISTIC|\bARTESANA|\bESCOLAR", r"\bATOMIC|QUADRO",
     (("1570", "PINCEL ARTE PLÁSTICA"), ("282", "PINCEL DESENHO"))),
    (r"(?:POUCH|POLASEAL|PLASTICO|FILME|REFIL)\b", r"\bPLASTIFICACAO|^POUCH|^POLASEAL", r"",
     (("15447", "FILME PLASTIFICAÇÃO DOCUMENTO"),)),
    (r"PASTA\b", r"\bA ?[/-]? ?Z\b|\bSUSPENSA|\bCATALOGO|\bELASTICO|\bSANFONADA|\bEM L\b|\bL\b"
     r"|\bPOLIONDA|\bGRAMPO|\bTRILHO|\bCLASSIFICADOR|\bARQUIVO", r"", (_PASTA,)),
    (r"(?:REFIL|LAMINA)\b", r"\bESTILETE", r"", (("15543", "LÂMINA ESTILETE"),)),
    # 106/6 (tapeçaria) está nos dois grupos; o de mesa, só no primeiro
    (r"GRAMPO\b", r"^GRAMPOS? (?:PARA |P/ ?)?(?:GRAMPEADOR|\d{1,3}/\d{1,2})", r"CIRURGIC|TRILHO",
     (("28", "GRAMPO GRAMPEADOR"), ("15324", "GRAMPO"))),
    (r"PAPEL\b", r"\bCONTACT", r"", (("74", "PAPEL AUTO-ADESIVO"),)),
    (r"PAPEL\b", r"^PAPEL (?:MADEIRA|KRAFT|PARDO)", r"", (("189", "PAPEL KRAFT"), ("10396", "PAPEL PARDO"))),
    (r"LANTERNA\b", r"\bMAO\b|\bPILHA|\bLED", r"CABECA|CAPACETE|VEIC", (("8712", "LANTERNA ELÉTRICA"),)),
    (r"BORRACHA\b", r"\bPONTEIRA|\bESCOLAR|\bBICOLOR|\bAPAGA|\bLAPIS", r"",
     (("205", "BORRACHA APAGADORA ESCRITA"),)),
    (r"FITA\b", r"\bCREPE|\bADESIVA|\bDUREX|\bDUPLA[ -]FACE", r"HOSPITALAR|CIRURGIC|MICROPOR|SILICONE|ANTIDERRAPANTE",
     (_FITA, ("7556", "FITA ADESIVA EMBALAGEM"))),
    (r"BOBINA\b", r"\bTERMICA|\bCALCULAR|\bIMPRESSORA", r"",
     (("14858", "BOBINA PAPEL IMPRESSORA"), ("104", "BOBINA MÁQUINA CALCULAR"))),
    (r"CAIXA\b", r"\bORGANIZADORA", r"", (("4149", "CAIXA PLÁSTICA"), ("18472", "ORGANIZADOR"))),
    (r"(?:EVA|E\.V\.A|FOLHA|PLACA)\b", r"\bEVA\b|E\.V\.A", r"\bCOLA\b", (("17523", "PAPEL EMBORRACHADO"),)),
)


def grupos(nome_do_item: str, pdms: list[dict]) -> list[dict]:
    """Os PDMs do nome (maiúsculo, sem acento); vazio quando não há regra."""
    nome = " ".join(nome_do_item.split())
    for comeco, exige, proibe, alvos in _REGRAS:
        if not re.match(comeco, nome) or not re.search(exige, nome) or \
                (proibe and re.search(proibe, nome)):
            continue
        por_codigo = {str(p["codigo"]): p for p in pdms}
        return [p for codigo, oficial in alvos
                if (p := por_codigo.get(codigo)) is not None
                and " ".join(p["nome"].split()) == oficial]
    return []
