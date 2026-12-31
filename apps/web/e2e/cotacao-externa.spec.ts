import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

/**
 * Cotação externa na pilha real: o servidor convida, o fornecedor responde
 * em outro navegador, SEM sessão, e o servidor aceita o preço.
 */
const estado = JSON.parse(readFileSync(process.env.GOVCONECT_E2E_ESTADO ?? "", "utf8")) as {
  contas: Record<string, { email: string; senha: string }>;
  externa: string;
};

async function entrar(page: Page, rotulo: string) {
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(estado.contas[rotulo].email);
  await page.getByLabel("Senha", { exact: true }).fill(estado.contas[rotulo].senha);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);
}

test("convite → resposta sem conta → conferência → aceite; outro município não vê", async ({ page, browser }) => {
  test.setTimeout(180_000);
  await entrar(page, "cotador_a");
  await page.goto(`/app/precos/${estado.externa}/fornecedores`);

  await page.getByTestId("novo-convite").locator("summary").click();
  await page.getByLabel("Razão social").fill("Fornecedor Fictício");
  await page.getByLabel("CNPJ do fornecedor").fill("11.222.333/0001-81");
  await page.getByLabel("Solicitação formal").fill("Ofício TESTE 1/2026");
  await page.getByLabel("Por que este fornecedor").fill("Fornecedor do ramo na região.");
  await page.getByRole("checkbox", { name: /Caneta/ }).check();
  await page.getByRole("button", { name: "Criar convite" }).click();
  const endereco = new URL((await page.getByTestId("endereco-do-convite").innerText()).trim());
  expect(endereco.pathname).toBe("/cotar");

  // Um PDF de verdade, feito pelo próprio navegador.
  const folha = await page.context().newPage();
  await folha.setContent("<h1>Proposta fictícia</h1><p>Caneta: R$ 2,40</p><p>Assinado: Pessoa Fictícia</p>");
  const pdf = { name: "proposta.pdf", mimeType: "application/pdf", buffer: await folha.pdf() };
  await folha.close();

  const deFora = await browser.newContext({ viewport: { width: 360, height: 780 } });
  const fornecedor = await deFora.newPage();
  const enderecos: string[] = [];
  fornecedor.on("request", (r) => enderecos.push(r.url(), r.headers().referer ?? ""));
  const seguir = () => fornecedor.getByRole("button", { name: "Continuar", exact: true }).click();
  await fornecedor.goto(`/cotar${endereco.hash}`);
  await fornecedor.getByLabel("Guardar rascunho neste navegador").check();
  await seguir();
  await fornecedor.getByLabel("CNPJ da empresa").fill("11.222.333/0001-81");
  await fornecedor.getByLabel("Seu nome").fill("Pessoa Fictícia");
  await fornecedor.getByLabel("Seu cargo").fill("Gerente");
  await fornecedor.getByLabel("E-mail").fill("vendas@example.invalid");
  await seguir();
  await expect(fornecedor.getByTestId("item-do-convite")).toHaveCount(1);
  await fornecedor.getByLabel("Preço por UN").fill("1.234");
  await seguir();
  await expect(fornecedor.getByText("Escreva com vírgula")).toBeVisible();
  // O modelo desce e volta pela API de verdade, em branco: nada para aplicar.
  await fornecedor.getByTestId("planilha").locator("summary").click();
  const [modelo] = await Promise.all([
    fornecedor.waitForEvent("download"),
    fornecedor.getByRole("button", { name: "Baixar modelo" }).click(),
  ]);
  await fornecedor.getByLabel("Planilha preenchida").setInputFiles(await modelo.path().then((caminho) => ({
    name: "proposta-de-precos.xlsx",
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: readFileSync(caminho),
  })));
  await expect(fornecedor.getByTestId("previa-da-planilha")).toContainText("0 com preço, 1 em branco, 0 com erro");
  await fornecedor.getByLabel("Preço por UN").fill("2,40");
  await seguir();
  await fornecedor.getByLabel("Proposta válida até").fill(new Date(Date.now() + 20 * 864e5).toISOString().slice(0, 10));
  await seguir();
  await expect(fornecedor.getByText("Anexe a proposta assinada em PDF.")).toBeVisible();
  await fornecedor.getByLabel("Proposta assinada em PDF").setInputFiles(pdf);
  await seguir();
  await expect(fornecedor.getByRole("button", { name: "Enviar cotação" })).toBeDisabled();
  expect(await fornecedor.evaluate(() => JSON.stringify(localStorage))).not.toContain(endereco.hash.slice(1));
  await fornecedor.getByLabel(/Confirmo que estes preços/).check();
  await fornecedor.getByRole("button", { name: "Enviar cotação" }).dblclick();
  await expect(fornecedor.getByText("Análise pelo órgão pendente")).toBeVisible();
  const protocolo = await fornecedor.getByTestId("protocolo").innerText();
  expect(protocolo).toMatch(/^CE-\d{8}-/);
  expect(await fornecedor.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  // O segredo nunca vai em endereço de requisição nem em Referer.
  expect(enderecos.filter((u) => u.split("#")[0].includes(endereco.hash.slice(1)))).toEqual([]);
  await fornecedor.reload();
  await expect(fornecedor.getByText("Este convite já foi respondido")).toBeVisible();
  await expect(fornecedor.getByTestId("protocolo")).toHaveText(protocolo);
  await deFora.close();

  await page.goto(`/app/precos/${estado.externa}/fornecedores?situacao=pendente`);
  await page.getByRole("link", { name: "Analisar Fornecedor Fictício" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Fornecedor Fictício" })).toBeVisible();
  const analise = page.url();
  const anexo = (await page.getByRole("link", { name: "Baixar PDF original" }).getAttribute("href")) ?? "";
  expect((await page.request.get(anexo)).headers()["content-type"]).toBe("application/pdf");
  await expect(page.getByText("R$ 2,40").first()).toBeVisible();
  // Receber não é verificar: sem conferência, nada se aceita.
  await expect(page.getByRole("button", { name: /^Aceitar item/ })).toBeDisabled();
  await expect(page.getByRole("button", { name: /^Recusar item/ })).toBeEnabled();

  // Outro município, com conta válida: nem a lista, nem a proposta, nem o PDF.
  const outro = await browser.newContext();
  const deB = await outro.newPage();
  await entrar(deB, "cotador_b");
  for (const url of [`/app/precos/${estado.externa}/fornecedores`, analise]) {
    await deB.goto(url);
    await expect(deB.getByText("Fornecedor Fictício")).toHaveCount(0);
    await expect(deB.getByText(/could not be found|não encontrad/i)).toBeVisible();
  }
  expect((await deB.request.get(anexo)).status()).toBe(404);
  await outro.close();

  await page.getByLabel(/Assinatura manuscrita/).check();
  await page.getByLabel("Os preços da tela são os do PDF").check();
  await page.getByLabel("Li os avisos de cada item").check();
  await page.getByRole("button", { name: "Registrar conferência" }).click();
  await expect(page.getByRole("heading", { name: "Proposta conferida" })).toBeVisible();
  await expect(page.getByText("Assinatura não verificada pelo sistema")).toBeVisible();
  await page.getByRole("button", { name: /^Aceitar item/ }).click();
  // Sem observação: a justificativa não é obrigatória.
  await page.getByRole("dialog").getByRole("button", { name: "Aceitar", exact: true }).click();
  await expect(page.getByRole("table").getByText("Aceito na cesta")).toBeVisible({ timeout: 30_000 });
});

test("endereço sem convite não diz por quê", async ({ page }) => {
  await page.goto("/cotar#nao-existe");
  await expect(page.getByText("Convite inexistente, vencido ou cancelado.")).toBeVisible();
});
