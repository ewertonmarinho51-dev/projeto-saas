import { readFileSync } from "node:fs";

import { afterEach, describe, expect, it, vi } from "vitest";

/**
 * O endereço canônico do site em produção é https://govconect.com, e cada
 * página pública registrada tem caminho, título e descrição próprios. O E2E
 * (e2e/site.spec.ts) prova o que o navegador recebe; aqui, o padrão.
 */
describe("site público", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it("sem GOVCONECT_SITE_URL, a canônica é https://govconect.com", async () => {
    vi.stubEnv("GOVCONECT_SITE_URL", undefined as unknown as string);
    const site = await import("../components/site");
    expect(site.SITE_URL).toBe("https://govconect.com");
    expect(site.metadados("/solucoes").alternates?.canonical).toBe("https://govconect.com/solucoes");
    expect(site.metadados("/").alternates?.canonical).toBe("https://govconect.com");
  });

  it("o ambiente troca a origem, sem barra no fim", async () => {
    vi.stubEnv("GOVCONECT_SITE_URL", "https://homologa.example/");
    const site = await import("../components/site");
    expect(site.SITE_URL).toBe("https://homologa.example");
    expect(site.urlPublica("/entrar/recuperar?expirado=1").href).toBe(
      "https://homologa.example/entrar/recuperar?expirado=1",
    );
  });

  it("caminhos, títulos e descrições são únicos, e página fora do registro é erro", async () => {
    const { PAGINAS, metadados } = await import("../components/site");
    for (const campo of ["caminho", "titulo", "descricao"] as const) {
      expect(new Set(PAGINAS.map((p) => p[campo])).size).toBe(PAGINAS.length);
    }
    expect(() => metadados("/inexistente")).toThrow();
  });

  // Na convivência, o que não está na lista do Caddy cai no Streamlit: a página
  // existe, os testes locais passam e o visitante nunca a vê.
  it("toda página pública tem rota para o Next no Caddy de convivência", async () => {
    const { PAGINAS } = await import("../components/site");
    const caddy = readFileSync(new URL("../../../implantacao/Caddyfile.convivencia", import.meta.url), "utf-8");
    const rotas = /^\s*@govconect path (.+)$/m.exec(caddy)![1].split(/\s+/);
    const atende = (caminho: string) =>
      rotas.some((r) => (r.endsWith("*") ? caminho.startsWith(r.slice(0, -1)) : r === caminho));
    // O `/` é do Streamlit de propósito (ADR-009).
    const publicas = PAGINAS.map((p) => p.caminho).filter((c) => c !== "/");
    // O endereço impresso no QR e o download do original.
    const doRelatorio = ["/verificar/7K3M-9QXA-2B4D-HV8E", "/verificar/7K3M-9QXA-2B4D-HV8E/arquivo"];
    expect([...publicas, ...doRelatorio].filter((c) => !atende(c))).toEqual([]);
  });

  it("mantém os títulos editoriais e inclui a entrada no sitemap público", async () => {
    const { PAGINAS, metadados } = await import("../components/site");
    const esperados = new Map([
      ["/", "Gov Conect — IA para Licitações e Pesquisa de Preços"],
      ["/entrar", "Entrar — Gov Conect"],
      ["/solucoes", "Soluções — Gov Conect"],
      ["/solucoes/documentos-ia", "Documentos com Inteligência Artificial"],
      ["/solucoes/pesquisa-de-precos", "Pesquisa de Preços"],
      ["/como-funciona", "Como Funciona"],
      ["/sobre", "Sobre a Gov Conect"],
      ["/contato", "Contato"],
      ["/verificar", "Verificar Relatório"],
      ["/privacidade", "Privacidade"],
    ]);
    expect(new Map(PAGINAS.map((pagina) => [pagina.caminho, pagina.titulo]))).toEqual(esperados);
    expect(metadados("/entrar").openGraph).toMatchObject({
      url: "https://govconect.com/entrar",
      title: "Entrar — Gov Conect",
    });
  });
});
