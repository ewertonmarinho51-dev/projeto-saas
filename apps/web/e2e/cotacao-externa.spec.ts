import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

/**
 * Cotação externa na pilha real: o servidor convida, o fornecedor responde
 * em outro navegador, SEM sessão, e o servidor aceita o preço.
 */
const estado = JSON.parse(readFileSync(process.env.GOVCONECT_E2E_ESTADO ?? "", "utf8")) as {
  contas: Record<string, { email: string; senha: string }>;
  externa: string;
};

test("convite → resposta sem conta → aceite", async ({ page, browser }) => {
  test.setTimeout(120_000);
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(estado.contas.cotador_a.email);
  await page.getByLabel("Senha", { exact: true }).fill(estado.contas.cotador_a.senha);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);
  await page.goto(`/app/precos/${estado.externa}`);

  await page.getByTestId("novo-convite").locator("summary").click();
  await page.getByLabel("Razão social").fill("Fornecedor Fictício");
  await page.getByLabel("CNPJ do fornecedor").fill("11.222.333/0001-81");
  await page.getByLabel("Solicitação formal").fill("Ofício TESTE 1/2026");
  await page.getByLabel("Por que este fornecedor").fill("Fornecedor do ramo na região.");
  await page.getByRole("checkbox", { name: /Caneta/ }).check();
  await page.getByRole("button", { name: "Criar convite" }).click();
  const endereco = new URL((await page.getByTestId("endereco-do-convite").innerText()).trim());
  expect(endereco.pathname).toBe("/cotar");

  const deFora = await browser.newContext();
  const fornecedor = await deFora.newPage();
  const enderecos: string[] = [];
  fornecedor.on("request", (r) => enderecos.push(r.url()));
  await fornecedor.goto(`/cotar${endereco.hash}`);
  await expect(fornecedor.getByTestId("item-do-convite")).toHaveCount(1);
  await fornecedor.getByLabel("Preço por UN").fill("1.234");
  await fornecedor.getByLabel("CNPJ da empresa").fill("11.222.333/0001-81");
  await fornecedor.getByLabel("Seu nome").fill("Pessoa Fictícia");
  await fornecedor.getByLabel("Proposta válida até").fill(new Date(Date.now() + 20 * 864e5).toISOString().slice(0, 10));
  await fornecedor.getByRole("button", { name: "Enviar cotação" }).click();
  await expect(fornecedor.getByText("Escreva com vírgula")).toBeVisible();
  // O erro não apaga o que foi digitado.
  await expect(fornecedor.getByLabel("Seu nome")).toHaveValue("Pessoa Fictícia");
  await fornecedor.getByLabel("Preço por UN").fill("2,40");
  await fornecedor.getByRole("button", { name: "Enviar cotação" }).click();
  const protocolo = await fornecedor.getByTestId("protocolo").innerText();
  expect(protocolo).toMatch(/^CE-\d{8}-/);
  // O segredo nunca vai em endereço de requisição.
  expect(enderecos.filter((u) => u.split("#")[0].includes(endereco.hash.slice(1)))).toEqual([]);
  await fornecedor.reload();
  await expect(fornecedor.getByText("Este convite já foi respondido")).toBeVisible();
  await deFora.close();

  await page.reload();
  const preco = page.getByTestId("preco-recebido");
  await expect(preco).toContainText("R$ 2,40");
  await expect(preco).toContainText("Pendente de avaliação humana");
  await preco.getByRole("button", { name: "Aceitar" }).click();
  await page.getByLabel("Motivo").fill("Preço compatível com a cesta.");
  await page.getByRole("button", { name: "Confirmar" }).click();
  await expect(preco).toContainText("Aceito na cesta");
});

test("endereço sem convite não diz por quê", async ({ page }) => {
  await page.goto("/cotar#nao-existe");
  await expect(page.getByText("Convite inexistente, vencido ou cancelado.")).toBeVisible();
});
