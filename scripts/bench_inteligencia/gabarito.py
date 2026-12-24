#!/usr/bin/env python3
"""Os 42 pares rotulados de cestas reais de produção (28/11/2026), pelo motor
atual e pela camada nova. Sem banco. Não serviram para escrever as regras."""
import json

from comum import RAIZ, Item, aceita_hoje


def main() -> int:
    from src.precos.inteligencia.relevancia import ACEITO, classificar

    pares = json.loads((RAIZ / "tests/fixtures/gabarito_cestas_producao_2026-11-28.json")
                       .read_text("utf-8"))["pares"]
    conta = {s: {"falsa": 0, "valida": 0} for s in ("hoje", "hoje+provado", "novo")}
    for p in pares:
        item = Item("G", p["item"], "", "construcao", "gabarito")
        linha = {"descricao": p["fonte"], "unidade": ""}
        c = classificar(p["item"], p["fonte"])
        conta["hoje"][p["rotulo"]] += aceita_hoje(item, linha, provado=False)
        conta["hoje+provado"][p["rotulo"]] += aceita_hoje(item, linha, provado=True)
        conta["novo"][p["rotulo"]] += c.decisao == ACEITO
        if (c.decisao == ACEITO) != (p["rotulo"] == "valida"):
            print(p["rotulo"], "→", c.decisao, "|", p["item"][:90], "|", p["fonte"][:150],
                  "=>", c.explicacao[:150])
    total = {r: sum(p["rotulo"] == r for p in pares) for r in ("falsa", "valida")}
    for sistema, n in conta.items():
        print(f"{sistema:13} aceitou {n['falsa']}/{total['falsa']} falsas e "
              f"{n['valida']}/{total['valida']} válidas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
