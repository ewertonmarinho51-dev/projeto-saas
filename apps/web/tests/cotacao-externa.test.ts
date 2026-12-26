import { describe, expect, it } from "vitest";

import { emReais, valorDigitado } from "../components/valor-digitado";

describe("preço digitado pelo fornecedor", () => {
  it.each([
    ["12,34", "12.34"],
    ["R$ 1.234,56", "1234.56"],
    ["1234,5678", "1234.5678"],
    ["10", "10"],
    ["12.34", "12.34"],
  ])("%s vira %s", (digitado, esperado) => expect(valorDigitado(digitado)).toBe(esperado));

  // "1.234": mil ou um e pouco? Pergunta de volta, não adivinha.
  it.each(["1.234", "", "abc", "-5", "12,34,56", "1,23456", "1e9", "=1+1", "1.23.4,5"])("recusa %s", (digitado) =>
    expect(valorDigitado(digitado)).toBeNull(),
  );
});

it("mostra o valor exato em reais", () => {
  expect(emReais("1234.5000")).toBe("1.234,50");
  expect(emReais("0.0375")).toBe("0,0375");
  expect(emReais("1234567")).toBe("1.234.567,00");
});
