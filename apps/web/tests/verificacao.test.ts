import { createHash } from "node:crypto";

import { afterEach, describe, expect, it, vi } from "vitest";

import { codigoParaEndereco, hashLegivel, momento, sha256Hex } from "../components/verificacao";

vi.mock("server-only", () => ({}));
vi.mock("next/headers", () => ({ headers: async () => new Headers({ "x-forwarded-for": "203.0.113.7, 10.0.0.1" }) }));
vi.mock("@/lib/api", () => ({ baseDaApi: () => "http://api:8000" }));

afterEach(() => vi.unstubAllGlobals());

describe("verificação de relatórios", () => {
  it("o hash calculado no navegador é o mesmo do servidor", async () => {
    const dados = new TextEncoder().encode("relatório fictício");
    expect(await sha256Hex(dados.buffer as ArrayBuffer)).toBe(createHash("sha256").update(dados).digest("hex"));
  });

  it("o código digitado não escapa do endereço", () => {
    expect(codigoParaEndereco(" 7k3m-9qxa 2b4d hv8e ")).toBe("7K3M-9QXA2B4DHV8E");
    expect(codigoParaEndereco("../../app?x=1#y")).toBe("APPX1Y");
    expect(codigoParaEndereco("%2e%2e/")).toBe("2E2E");
    expect(codigoParaEndereco(["a"])).toBe("");
    expect(codigoParaEndereco("A".repeat(500))).toHaveLength(40);
  });

  it("formata data no horário de Brasília e hash em grupos", () => {
    expect(momento("2026-12-24T03:15:00+00:00")).toContain("00:15");
    expect(momento(null)).toBe("");
    expect(hashLegivel("a".repeat(64)).split(" ")).toHaveLength(8);
  });

  it.each([
    [200, { codigo: "X" }, "encontrado"],
    [404, { code: "NOT_FOUND" }, "inexistente"],
    // 404 que não é da API (rota ausente, proxy) não prova inexistência.
    [404, { detail: "Not Found" }, "indisponivel"],
    [429, { code: "RATE_LIMITED" }, "limite"],
    [503, { code: "VERIFICATION_UNAVAILABLE" }, "indisponivel"],
    [500, {}, "indisponivel"],
  ])("resposta %i vira %s %s", async (status, corpo, esperado) => {
    const buscar = vi.fn(async () => Response.json(corpo, { status }));
    vi.stubGlobal("fetch", buscar);
    const { consultarVerificacao } = await import("../lib/verificacao");
    expect((await consultarVerificacao("ABC")).estado).toBe(esperado);
    const [, init] = buscar.mock.calls[0] as unknown as [string, { headers: Record<string, string> }];
    expect(init.headers).toEqual({ "X-Visitante": "203.0.113.7" });
  });

  it("rede fora é indisponível, nunca inexistente", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new Error("rede"))));
    const { consultarVerificacao } = await import("../lib/verificacao");
    expect((await consultarVerificacao("ABC")).estado).toBe("indisponivel");
  });
});
