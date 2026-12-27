import { describe, expect, it } from "vitest";

import { diaDeBrasilia, hojeEmBrasilia } from "@/components/data";

describe("datas no horário de Brasília", () => {
  it("à noite, o dia é o de Brasília e não o do servidor em UTC", () => {
    expect(diaDeBrasilia("2026-09-05T01:30:00+00:00")).toBe("04/09/2026");
    expect(hojeEmBrasilia(new Date("2027-01-01T01:30:00Z"))).toBe("2026-12-31");
  });

  it("de dia, os dois coincidem", () => {
    expect(diaDeBrasilia("2026-09-04T15:00:00+00:00")).toBe("04/09/2026");
    expect(hojeEmBrasilia(new Date("2026-12-27T15:00:00Z"))).toBe("2026-12-27");
  });

  it("sem data legível, traço", () => {
    for (const vazio of [null, undefined, "", "ontem"]) expect(diaDeBrasilia(vazio)).toBe("—");
  });
});
