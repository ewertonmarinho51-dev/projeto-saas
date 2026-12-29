import { describe, expect, it } from "vitest";

import { blocosDeTexto } from "@/components/blocos-de-texto";

describe("texto da resposta do GovBot", () => {
  it("traço vira lista, com o subitem marcado, e a frase seguinte volta a parágrafo", () => {
    expect(blocosDeTexto("Diferenças:\n\n- Propósito:\n  - DFD: a demanda\n  - ETP: a solução\n\n- Autor\n\nEm suma.")).toEqual([
      { tipo: "p", texto: "Diferenças:" },
      {
        tipo: "ul",
        itens: [
          { texto: "Propósito:", nivel: 0 },
          { texto: "DFD: a demanda", nivel: 1 },
          { texto: "ETP: a solução", nivel: 1 },
          { texto: "Autor", nivel: 0 },
        ],
      },
      { tipo: "p", texto: "Em suma." },
    ]);
  });

  it("linha quebrada continua o bloco e hífen no meio da frase não vira lista", () => {
    expect(blocosDeTexto("Prazo de 12 meses\n- até a entrega - conferir\nno contrato")).toEqual([
      { tipo: "p", texto: "Prazo de 12 meses" },
      { tipo: "ul", itens: [{ texto: "até a entrega - conferir no contrato", nivel: 0 }] },
    ]);
    expect(blocosDeTexto("")).toEqual([]);
  });
});
