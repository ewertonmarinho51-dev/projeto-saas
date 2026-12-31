import { describe, expect, it, vi } from "vitest";

import { cnpjFormatado, conflitos, defeitoDoPdf, itensParaEnviar, quantidadeLida, resumir, totalDoItem, VAZIO, type ItemPedido } from "../components/proposta";
import { apagarRascunho, armazenamento, guardarRascunho, lerRascunho, SEM_DADOS } from "../components/rascunho";
import { lerProposta } from "../lib/proposta-recebida";

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const item = (n: number, quantidade: string | null = "1.0000"): ItemPedido => ({ id: ID(n), numero: n, descricao: `Item ${n}`, unidade: "UN", quantidade });
const preco = (valor: string, resto = {}) => ({ ...VAZIO, valor, ...resto });

describe("conta exata, sem ponto flutuante", () => {
  it.each([
    ["2,40", "1000.0000", "2400.00"],
    ["0,0050", "1.0000", "0.01"], // meio centavo sobe, como na API
    ["0,0049", "1.0000", "0.00"],
    ["123456789,1234", "3.0000", "370370367.37"],
    ["1,10", "3", "3.30"], // 3.3000000000000003 em ponto flutuante
  ])("%s x %s = %s", (valor, quantidade, total) => expect(totalDoItem(item(1, quantidade), preco(valor))).toBe(total));

  it("sem quantidade não inventa total, nem do item nem da proposta", () => {
    expect(totalDoItem(item(1, null), preco("1,00"))).toBeNull();
    expect(resumir([item(1, null), item(2)], { [ID(1)]: preco("1,00"), [ID(2)]: preco("1,00") }).total).toBeNull();
  });
});

describe("resposta parcial", () => {
  const itens = [item(1), item(2), item(3), item(4), item(5)];
  const precos = { [ID(1)]: preco("2,00"), [ID(2)]: preco("  "), [ID(3)]: preco("9,00", { naoCotado: true }), [ID(4)]: preco("1.234"), [ID(5)]: preco("0,00") };

  it("em branco e não cotado ficam de fora; ambíguo e zero são erro", () => {
    const r = resumir(itens, precos);
    expect(r.cotados).toBe(1);
    expect(r.naoCotados.map((i) => i.numero)).toEqual([2, 3]);
    expect(Object.keys(r.erros)).toEqual([ID(4), ID(5)]);
    expect(r.total).toBe("2.00");
  });

  it("não cotado não vai no envio, mesmo com preço digitado antes", () => {
    expect((JSON.parse(itensParaEnviar(itens.slice(0, 3), precos)) as { id: string }[]).map((x) => x.id)).toEqual([ID(1)]);
  });
});

it("planilha: só acusa conflito quando o valor muda", () => {
  const lidos = [1, 2, 3, 4].map((n) => ({ item_id: ID(n), valor_unitario: "2.4000" }));
  expect(conflitos(lidos, { [ID(1)]: preco("2,40"), [ID(2)]: preco("2,41"), [ID(3)]: preco("", { naoCotado: true }) })).toEqual([ID(2), ID(3)]);
});

it("formatos de tela", () => {
  expect(cnpjFormatado("11222333000181")).toBe("11.222.333/0001-81");
  expect([quantidadeLida("1000.0000"), quantidadeLida("2.5000"), quantidadeLida("100")]).toEqual(["1000", "2,5", "100"]);
});

it("PDF: obrigatório, com extensão e até 5 MB", () => {
  expect(defeitoDoPdf(null)).toMatch(/Anexe/);
  expect(defeitoDoPdf({ name: "a.pdf", size: 0 })).toMatch(/Anexe/);
  expect(defeitoDoPdf({ name: "a.png", size: 9 })).toMatch(/PDF/);
  expect(defeitoDoPdf({ name: "a.pdf", size: 5 * 1024 * 1024 + 1 })).toMatch(/5 MB/);
  expect(defeitoDoPdf({ name: "A.PDF", size: 9 })).toBeNull();
});

describe("rascunho local", () => {
  const guarda = () => {
    const m = new Map<string, string>();
    return { m, getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k) };
  };
  const pedido = { fornecedor: "Empresa Fictícia", expira_em: "2027-01-01T00:00:00Z", itens: [item(1)] };
  const dados = { empresa: { ...SEM_DADOS, respondente: "Pessoa" }, precos: { [ID(1)]: preco("2,40") } };

  it("volta igual, e só para o mesmo convite", () => {
    const g = guarda();
    expect(guardarRascunho(g, pedido, dados)).toBe(true);
    expect(lerRascunho(g, pedido)).toEqual(dados);
    expect(lerRascunho(g, { ...pedido, fornecedor: "Concorrente" })).toBeNull();
    apagarRascunho(g, pedido);
    expect(g.m.size).toBe(0);
  });

  it("guarda só o que declara: nada do que vier a mais", () => {
    const g = guarda();
    guardarRascunho(g, { ...pedido, segredo: "SEGREDO" } as typeof pedido, { ...dados, segredo: "SEGREDO", pdf: "PDF" } as typeof dados);
    expect(JSON.stringify([...g.m])).not.toMatch(/SEGREDO|"pdf"/);
  });

  it("conteúdo estranho ou navegador que recusa não derruba a tela", () => {
    const g = guarda();
    guardarRascunho(g, pedido, dados);
    const chave = [...g.m.keys()][0];
    g.m.set(chave, "{");
    expect(lerRascunho(g, pedido)).toBeNull();
    g.m.set(chave, JSON.stringify({ empresa: { cnpj: 5 }, precos: { [ID(1)]: { valor: {}, naoCotado: "sim" }, outro: preco("1") } }));
    expect(lerRascunho(g, pedido)).toEqual({ empresa: SEM_DADOS, precos: { [ID(1)]: VAZIO } });
    const recusa = () => {
      throw new Error("bloqueado");
    };
    expect(guardarRascunho({ getItem: recusa, setItem: recusa, removeItem: recusa }, pedido, dados)).toBe(false);
  });
});

it("navegador que bloqueia até o acesso ao armazenamento não derruba o formulário", () => {
  const pedido = { fornecedor: "A", expira_em: "x", itens: [item(1)] };
  vi.stubGlobal("window", {
    get localStorage() {
      throw new DOMException("bloqueado", "SecurityError");
    },
  });
  expect(armazenamento()).toBeNull();
  vi.unstubAllGlobals();
  expect(lerRascunho(null, pedido)).toBeNull();
  expect(guardarRascunho(null, pedido, { empresa: SEM_DADOS, precos: {} })).toBe(false);
  expect(() => apagarRascunho(null, pedido)).not.toThrow();
});

describe("a proposta conferida no servidor", () => {
  const form = (muda: Record<string, string | File | null> = {}) => {
    const f = new FormData();
    const base = {
      valida_ate: "2027-02-01",
      itens: JSON.stringify([{ id: ID(1), unidade: "UN", valor: "2,40", marca: "", observacao: "", extra: "x" }]),
      anexo: new File(["%PDF-1.4"], "proposta.pdf"),
      ...muda,
    };
    for (const [k, v] of Object.entries(base)) if (v !== null) f.set(k, v);
    return f;
  };

  it("monta o corpo com o preço exato e o PDF, sem campo a mais", async () => {
    const r = await lerProposta(form());
    expect(r).toEqual({
      erro: null,
      itens: [{ item_id: ID(1), valor_unitario: "2.40", unidade: "UN", valida_ate: "2027-02-01", marca: "", observacao: "" }],
      anexo: { anexo_nome: "proposta.pdf", anexo_base64: Buffer.from("%PDF-1.4").toString("base64") },
    });
  });

  it.each([
    ["sem PDF", { anexo: null }, /Anexe/],
    ["anexo que é texto", { anexo: "proposta.pdf" }, /Anexe/],
    ["imagem", { anexo: new File(["x"], "a.png") }, /PDF/],
    ["sem validade", { valida_ate: "" }, /vale/],
    ["sem item", { itens: "[]" }, /pelo menos um/],
    ["JSON quebrado", { itens: "{" }, /Confira os itens/],
    ["item nulo", { itens: "[null]" }, /Não entendi/],
    ["fórmula", { itens: JSON.stringify([{ id: ID(1), valor: "=1+1" }]) }, /Não entendi/],
    ["item sem código", { itens: JSON.stringify([{ id: "x", valor: "1,00" }]) }, /Não entendi/],
    ["itens demais", { itens: JSON.stringify(Array(301).fill({})) }, /Confira os itens/],
  ])("%s", async (_, muda, esperado) => {
    const r = await lerProposta(form(muda));
    expect(r.erro).toMatch(esperado);
  });
});

// As ações sem conta não falam com a API antes de conferir o básico.
vi.mock("server-only", () => ({}));
vi.mock("next/headers", () => ({ headers: async () => new Headers() }));
const { chamadas } = vi.hoisted(() => ({ chamadas: [] as string[] }));
vi.mock("../lib/cotacao-externa", () => ({
  chamarSemConta: async (c: string) => void chamadas.push(c),
  baixarPlanilhaSemConta: async () => void chamadas.push("planilha"),
}));
vi.mock("@/lib/cotacao-externa", () => ({
  chamarSemConta: async (c: string) => void chamadas.push(c),
  baixarPlanilhaSemConta: async () => void chamadas.push("planilha"),
}));
vi.mock("@/lib/api", () => ({ ErroDaApi: class extends Error {} }));

it("portal: segredo malformado, falta de confirmação ou de PDF não chegam à API", async () => {
  const { baixarPlanilha, enviarResposta, lerPlanilha } = await import("../app/cotar/acoes");
  const f = new FormData();
  f.set("segredo", "curto");
  expect((await baixarPlanilha("curto")).erro).toMatch(/inexistente/);
  expect((await lerPlanilha(f)).erro).toMatch(/inexistente/);
  expect((await enviarResposta(f)).erro).toMatch(/inexistente/);
  f.set("segredo", "A".repeat(43));
  f.set("chave", ID(9));
  expect((await enviarResposta(f)).erro).toMatch(/Confirme/);
  f.set("confirmado", "1");
  f.set("valida_ate", "2027-02-01");
  f.set("itens", JSON.stringify([{ id: ID(1), valor: "1,00" }]));
  expect((await enviarResposta(f)).erro).toMatch(/Anexe/);
  f.set("planilha", new File(["x"], "a.xlsm"));
  expect((await lerPlanilha(f)).erro).toMatch(/XLSX/);
  expect(chamadas).toEqual([]);
});
