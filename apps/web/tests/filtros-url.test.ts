import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { Button } from "../design-system/components/actions/Button";
import { ASSINATURA, consultaDasCotacoes, enderecoDasCotacoes, lerFiltrosDeCotacoes } from "../components/cotacoes-url";
import { IndicadoresDeProcessos } from "../components/indicadores-processos";
import { consultaDaApi, endereco, filtrosAtivos, lerFiltros, paginaAnterior, proximaPagina, semFiltros, temFiltro } from "../components/processos-url";

const UNIDADE = "00000000-0000-4000-8000-000000000001";
const daUrl = (url: string) => lerFiltros(Object.fromEntries(new URL(url, "http://x").searchParams));

describe("processos: o estado mora na URL", () => {
  it("vai e volta sem perder nada", () => {
    const url = `/app/processos?q=caneta&situacao=em_revisao&etapa=tr&unidade=${UNIDADE}&periodo=30&meus=1&ordenar=nome&direcao=asc`;
    expect(endereco(daUrl(url))).toBe(url);
  });

  it("ignora o que não conhece", () => {
    const f = lerFiltros({ situacao: "todas", etapa: "x", unidade: "1 or 1=1", periodo: "9999", meus: "sim", ordenar: "tenant_id", direcao: "x", cursor: "a b", anteriores: "a.b c" });
    expect(Object.values(f).filter(Boolean)).toEqual([]);
    expect(lerFiltros({ q: ["a", "b"] }).q).toBe("a");
  });

  it("filtro novo volta à primeira página", () => {
    expect(endereco(daUrl("/app/processos?cursor=abc&anteriores=x"), { situacao: "concluido" })).toBe("/app/processos?situacao=concluido");
  });

  it("anterior desfaz próxima, até a primeira", () => {
    const p1 = daUrl("/app/processos?q=x");
    const p2 = daUrl(proximaPagina(p1, "c2"));
    const p3 = daUrl(proximaPagina(p2, "c3"));
    expect(paginaAnterior(p3)).toBe(endereco(p2, { cursor: "c2" }));
    expect(paginaAnterior(p2)).toBe("/app/processos?q=x");
  });

  it("a API recebe data, não rótulo de período, no dia de Brasília", () => {
    const consulta = new URLSearchParams(consultaDaApi({ periodo: "7", meus: "1", situacao: "andamento" }, new Date("2026-12-29T01:00:00Z")));
    expect(Object.fromEntries(consulta)).toEqual({ limit: "20", situacao: "andamento", meus: "true", atualizado_desde: "2026-12-21" });
  });

  it("limpar tira os filtros e preserva a ordem", () => {
    const f = daUrl("/app/processos?q=x&meus=1&ordenar=nome&direcao=asc");
    expect(filtrosAtivos(f, []).map((a) => a.sem)).toEqual(["/app/processos?meus=1&ordenar=nome&direcao=asc", "/app/processos?q=x&ordenar=nome&direcao=asc"]);
    expect(semFiltros(f)).toBe("/app/processos?ordenar=nome&direcao=asc");
    expect(temFiltro(daUrl(semFiltros(f)))).toBe(false);
  });

  it("indicador ligado desliga no segundo clique, e o número é o da API", () => {
    const painel = { total: 9, andamento: 7, em_elaboracao: 1, em_revisao: 4, aguardando_precos: 2, concluido: 2, unidades: [] };
    const html = renderToStaticMarkup(createElement(IndicadoresDeProcessos, { painel, filtros: { q: "x", situacao: "em_revisao" } }));
    const links = [...html.matchAll(/<a\b[^>]*>/g)].map((m) => m[0]);
    expect(links).toHaveLength(4);
    expect(links.filter((l) => l.includes('aria-current="true"'))).toHaveLength(1);
    expect(links[1]).toContain('href="/app/processos?q=x"');
    expect(links[0]).toContain("situacao=andamento");
    expect([...html.matchAll(/gc-kpi__value">(\d+)/g)].map((m) => m[1])).toEqual(["7", "4", "2", "2"]);
  });
});

it("botão que é link mantém o nome acessível", () => {
  for (const reloadDocument of [false, true]) {
    const html = renderToStaticMarkup(createElement(Button, { href: "/x", reloadDocument, "aria-label": "Analisar Fornecedor A" }, "Analisar"));
    expect(html).toContain('aria-label="Analisar Fornecedor A"');
  }
});

describe("cotações: filtros na URL", () => {
  it("lê, limpa e traduz para a API", () => {
    const f = lerFiltrosDeCotacoes({ situacao: "pendente", origem: "manual", q: " 11.222 ", ordem: "prazo:asc", pagina: "3" });
    expect(Object.fromEntries(new URLSearchParams(consultaDasCotacoes(f)))).toEqual({ ordenar: "prazo", direcao: "asc", situacao: "pendente", origem: "manual", q: "11.222", pagina: "3" });
    expect(enderecoDasCotacoes("P", f, { situacao: undefined })).toBe("/app/precos/P/fornecedores?origem=manual&q=11.222&ordem=prazo%3Aasc");
    expect(Object.values(lerFiltrosDeCotacoes({ situacao: "constructor", origem: "x", ordem: "cnpj:asc", pagina: "-1" })).filter(Boolean)).toEqual([]);
  });

  it("nenhuma conferência se diz verificada", () => {
    expect(Object.values(ASSINATURA).join(" ")).not.toMatch(/verificad|válida\b/i);
  });
});
