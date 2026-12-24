import { readFileSync } from "node:fs";
import { crc32 } from "node:zlib";

import { expect, type Locator, type Page } from "@playwright/test";

/**
 * Apoio da suíte da jornada do servidor. Só dados fictícios, na pilha
 * descartável (`apps/api/tests_rls/pilha.py`): nenhum teste daqui aceita URL
 * de fora da máquina.
 */
type Conta = { email: string; senha: string };
export const estado = JSON.parse(readFileSync(process.env.GOVCONECT_E2E_ESTADO ?? "", "utf8")) as {
  contas: Record<string, Conta>;
  jornada: Record<"etp" | "tr" | "edital", string>;
};

const alvo = new URL(process.env.GOVCONECT_E2E_URL ?? "http://localhost:3000").hostname;
if (!["localhost", "127.0.0.1"].includes(alvo)) {
  throw new Error(`A suíte da jornada grava dados: só roda contra a pilha local, não contra ${alvo}.`);
}

export const TELAS = "e2e/resultados/telas/jornada";

/** Cada conta aceita 5 entradas por 15 minutos: um bloco de testes, uma conta. */
export async function entrar(page: Page, rotulo: string) {
  const conta = estado.contas[rotulo];
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(conta.email);
  await page.getByLabel("Senha", { exact: true }).fill(conta.senha);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);
}

/** Erros que o navegador viu: console, exceção e resposta 5xx. */
export function vigiar(page: Page) {
  const erros: string[] = [];
  page.on("console", (m) => m.type() === "error" && erros.push(`console: ${m.text()}`));
  page.on("pageerror", (e) => erros.push(`exceção: ${e.message}`));
  page.on("response", (r) => r.status() >= 500 && erros.push(`${r.status()} ${r.request().method()} ${r.url()}`));
  return erros;
}

export async function novaPesquisa(page: Page, nome: string): Promise<string> {
  await page.goto("/app/precos/nova");
  await page.getByLabel("Nome da pesquisa").fill(nome);
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await page.waitForURL(/\?criada=1$/);
  return page.url().split("/app/precos/")[1].split("?")[0];
}

export const itens = (page: Page) => page.locator("section[aria-labelledby=titulo-itens] tbody tr");

/** Abre um `<details>` se estiver fechado. */
export async function abrir(detalhe: Locator) {
  if (!(await detalhe.evaluate((e) => (e as HTMLDetailsElement).open))) await detalhe.locator(":scope > summary").click();
}

/** Preenche "inclua um item à mão", sem enviar. */
export async function preencherItem(page: Page, descricao: string, unidade: string, quantidade: string) {
  await abrir(page.getByTestId("area-importacao"));
  await abrir(page.getByTestId("incluir-item"));
  const form = page.getByTestId("novo-item");
  await form.getByLabel("Descrição").fill(descricao);
  await form.getByLabel("Unidade").fill(unidade);
  await form.getByLabel("Quantidade").fill(quantidade);
  return form;
}

export async function incluirItem(page: Page, descricao: string, unidade: string, quantidade: string) {
  const antes = await itens(page).count();
  const form = await preencherItem(page, descricao, unidade, quantidade);
  await form.getByRole("button", { name: "Incluir item" }).click();
  await expect(itens(page)).toHaveCount(antes + 1);
}

export async function coletar(page: Page) {
  await page.getByRole("button", { name: "Coletar preços" }).click();
  await expect(page.getByTestId("progresso-coleta")).toHaveAttribute("data-job", "succeeded", { timeout: 90_000 });
}

/** Planilha XLSX mínima (ZIP sem compressão), para variar o conteúdo sem dependência nova. */
export function planilha(linhas: string[][], name = "itens-ficticios.xlsx") {
  const xml = (t: string) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const celulas = linhas
    .map((l) => `<row>${l.map((c) => `<c t="inlineStr"><is><t>${xml(c)}</t></is></c>`).join("")}</row>`)
    .join("");
  const cab = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
  const ns = "http://schemas.openxmlformats.org";
  const partes: Record<string, string> = {
    "[Content_Types].xml": `${cab}<Types xmlns="${ns}/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>`,
    "_rels/.rels": `${cab}<Relationships xmlns="${ns}/package/2006/relationships"><Relationship Id="rId1" Type="${ns}/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>`,
    "xl/workbook.xml": `${cab}<workbook xmlns="${ns}/spreadsheetml/2006/main" xmlns:r="${ns}/officeDocument/2006/relationships"><sheets><sheet name="Itens" sheetId="1" r:id="rId1"/></sheets></workbook>`,
    "xl/_rels/workbook.xml.rels": `${cab}<Relationships xmlns="${ns}/package/2006/relationships"><Relationship Id="rId1" Type="${ns}/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>`,
    "xl/worksheets/sheet1.xml": `${cab}<worksheet xmlns="${ns}/spreadsheetml/2006/main"><sheetData>${celulas}</sheetData></worksheet>`,
  };
  const corpo: Buffer[] = [];
  const indice: Buffer[] = [];
  let posicao = 0;
  for (const [nome, texto] of Object.entries(partes)) {
    const n = Buffer.from(nome);
    const d = Buffer.from(texto);
    const comum = Buffer.alloc(26);
    comum.writeUInt16LE(20, 0); // versão
    comum.writeUInt16LE(0x21, 8); // data: 01/01/1980
    comum.writeUInt32LE(crc32(d), 10);
    comum.writeUInt32LE(d.length, 14);
    comum.writeUInt32LE(d.length, 18);
    comum.writeUInt16LE(n.length, 22);
    corpo.push(Buffer.from("PK\x03\x04", "latin1"), comum, n, d);
    const fim = Buffer.alloc(14);
    fim.writeUInt32LE(posicao, 10);
    indice.push(Buffer.from("PK\x01\x02\x14\x00", "latin1"), comum, fim, n);
    posicao += 30 + n.length + d.length;
  }
  const central = Buffer.concat(indice);
  const rodape = Buffer.alloc(18);
  rodape.writeUInt16LE(Object.keys(partes).length, 4);
  rodape.writeUInt16LE(Object.keys(partes).length, 6);
  rodape.writeUInt32LE(central.length, 8);
  rodape.writeUInt32LE(posicao, 12);
  return {
    name,
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: Buffer.concat([...corpo, central, Buffer.from("PK\x05\x06", "latin1"), rodape]),
  };
}
