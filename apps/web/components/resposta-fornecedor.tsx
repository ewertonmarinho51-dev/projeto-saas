"use client";

import { useEffect, useRef, useState, useTransition, type FormEvent } from "react";

import { abrirConvite, enviarResposta, type ConviteAberto, type Recibo } from "@/app/cotar/acoes";
import { instanteDeBrasilia } from "@/components/data";
import { Alert, Button, Card, Checkbox, DataList, DataTable, Field, FileUpload, Input, PageHead, Spinner, Stepper, TableContainer, Textarea } from "@/design-system";

import { baixarNoNavegador } from "./baixar-no-navegador";
import { CamposDePreco } from "./campos-de-preco";
import { PlanilhaDoFornecedor } from "./planilha-do-fornecedor";
import { defeitoDoPdf, itensParaEnviar, quantidadeLida, resumir, totalDoItem, type Precos } from "./proposta";
import { apagarRascunho, guardarRascunho, lerRascunho, SEM_DADOS, type DadosDaEmpresa } from "./rascunho";
import { emReais, valorDigitado } from "./valor-digitado";

const ETAPAS = ["Pedido", "Empresa", "Preços", "Proposta assinada", "Revisão"];

/** Abre o convite; o preenchimento só começa com ele aberto. */
export function RespostaDoFornecedor() {
  const [segredo, setSegredo] = useState("");
  const [convite, setConvite] = useState<ConviteAberto | null>(null);
  const [erro, setErro] = useState<string | null>(null);

  useEffect(() => {
    let vivo = true;
    // O segredo vem do fragmento, que o navegador não manda a servidor nenhum.
    const doEndereco = window.location.hash.slice(1);
    void abrirConvite(doEndereco)
      .catch(() => ({ dados: null, erro: "Não foi possível abrir agora. Recarregue a página." }))
      .then(({ dados, erro: falha }) => {
        if (!vivo) return;
        setSegredo(doEndereco);
        setConvite(dados);
        setErro(falha);
      });
    return () => {
      vivo = false;
    };
  }, []);

  if (!convite) return erro ? <Alert variant="error" title={erro} /> : <Spinner label="Abrindo o convite" />;
  if (convite.estado === "respondido") {
    return <JaRespondido protocolo={convite.protocolo} recebida_em={convite.recebida_em} />;
  }
  if (convite.itens.length === 0) {
    return <Alert variant="warning" title="Este convite não tem itens">Fale com o órgão que o enviou.</Alert>;
  }
  return <Preenchimento segredo={segredo} convite={convite} />;
}

function JaRespondido({ protocolo, recebida_em }: { protocolo: string; recebida_em: string }) {
  return (
    <Alert variant="success" title="Este convite já foi respondido">
      Protocolo <strong className="gc-mono" data-testid="protocolo">{protocolo}</strong>, em {instanteDeBrasilia(recebida_em)}. Para
      corrigir, peça um novo convite ao órgão.
    </Alert>
  );
}

function Preenchimento({ segredo, convite }: { segredo: string; convite: ConviteAberto }) {
  const [achado] = useState(() => lerRascunho(window.localStorage, convite));
  // Uma por CONTEÚDO: reenviar a mesma proposta devolve o mesmo recibo; mudou
  // algo depois de uma queda, é outro envio, e o banco diz se já havia um.
  const envio = useRef({ conteudo: "", chave: "" });
  const [etapa, setEtapa] = useState(0);
  const [empresa, setEmpresa] = useState<DadosDaEmpresa>(achado?.empresa ?? SEM_DADOS);
  const [precos, setPrecos] = useState<Precos>(achado?.precos ?? {});
  const [pdf, setPdf] = useState<File | null>(null);
  const [confirmado, setConfirmado] = useState(false);
  const [guardar, setGuardar] = useState(!!achado);
  const [erros, setErros] = useState<Record<string, string>>({});
  const [erro, setErro] = useState<string | null>(null);
  const [recibo, setRecibo] = useState<Recibo | null>(null);
  const [enviando, iniciar] = useTransition();
  const titulo = useRef<HTMLHeadingElement>(null);
  const primeira = useRef(true);

  const resumo = resumir(convite.itens, precos);
  const defeitoDoArquivo = defeitoDoPdf(pdf);

  useEffect(() => {
    if (guardar && !recibo) guardarRascunho(window.localStorage, convite, { empresa, precos });
  }, [guardar, recibo, convite, empresa, precos]);

  // Etapa nova: o foco vai ao título dela, para quem usa leitor de tela ou teclado.
  useEffect(() => {
    if (primeira.current) primeira.current = false;
    else titulo.current?.focus();
  }, [etapa, recibo]);

  function ir(destino: number) {
    setErros({});
    setErro(null);
    setEtapa(destino);
  }
  function mudarRascunho(ligado: boolean) {
    setGuardar(ligado);
    if (!ligado) apagarRascunho(window.localStorage, convite);
  }
  const dado = (nome: keyof DadosDaEmpresa) => ({
    id: nome,
    value: empresa[nome],
    onChange: (e: { target: { value: string } }) => setEmpresa((x) => ({ ...x, [nome]: e.target.value })),
  });

  // `onSubmit`, e não `action`: o React limpa o formulário depois da action,
  // e um erro apagaria o que foi digitado.
  function avancar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    if (enviando) return;
    if (etapa === 2) {
      setErros(resumo.erros);
      const comErro = Object.keys(resumo.erros)[0];
      if (comErro) {
        document.getElementById(`valor_${comErro}`)?.focus();
        return setErro("Há preço que não entendemos. Corrija os campos marcados.");
      }
      if (resumo.cotados === 0) return setErro("Informe o preço de pelo menos um item.");
    }
    if (etapa === 3 && defeitoDoArquivo) return setErro(defeitoDoArquivo);
    if (etapa < 4) return ir(etapa + 1);
    enviar();
  }

  function enviar() {
    if (!pdf || !confirmado) return;
    const form = new FormData();
    form.set("segredo", segredo);
    for (const [k, v] of Object.entries(empresa)) form.set(k, v);
    form.set("confirmado", "1");
    form.set("anexo", pdf);
    form.set("itens", itensParaEnviar(convite.itens, precos));
    const conteudo = JSON.stringify([empresa, form.get("itens"), pdf.name, pdf.size, pdf.lastModified]);
    if (envio.current.conteudo !== conteudo) envio.current = { conteudo, chave: crypto.randomUUID() };
    form.set("chave", envio.current.chave);
    setErro(null);
    iniciar(async () => {
      try {
        const { dados, erro: falha } = await enviarResposta(form);
        if (dados) {
          apagarRascunho(window.localStorage, convite);
          setRecibo(dados);
        }
        setErro(falha);
      } catch {
        setErro("A conexão caiu. Tudo continua aqui: envie de novo, sem risco de duplicar.");
      }
    });
  }

  if (recibo?.estado === "respondido") return <JaRespondido {...recibo} />;
  if (recibo) {
    const comprovante = [
      "COMPROVANTE DE RECEBIMENTO DE COTAÇÃO",
      `Protocolo: ${recibo.protocolo}`,
      `Recebida em: ${instanteDeBrasilia(recibo.recebida_em)} (horário de Brasília)`,
      `Órgão: ${convite.orgao}`,
      `Solicitação: ${convite.solicitacao}`,
      `Empresa: ${convite.fornecedor}`,
      `Itens cotados: ${resumo.cotados} de ${convite.itens.length}`,
      ...(resumo.total ? [`Total: R$ ${emReais(resumo.total)}`] : []),
      `Arquivo: ${pdf?.name ?? ""}`,
      "",
      "Este comprovante registra o recebimento. A análise pelo órgão está pendente.",
    ].join("\r\n");
    return (
      <div className="grid gap-5">
        <h1 ref={titulo} tabIndex={-1} className="text-[length:var(--gc-fs-2xl)] font-[number:var(--weight-semibold)] outline-none">
          Cotação recebida
        </h1>
        <Alert variant="success" title="Análise pelo órgão pendente">
          O órgão ainda vai conferir a proposta e a assinatura. Guarde o protocolo: a página não mostra os preços de novo.
        </Alert>
        <Card>
          <DataList
            items={[
              { label: "Protocolo", value: <strong className="gc-mono" data-testid="protocolo">{recibo.protocolo}</strong> },
              { label: "Recebida em", value: `${instanteDeBrasilia(recibo.recebida_em)} (Brasília)` },
              { label: "Empresa", value: convite.fornecedor },
              { label: "Itens cotados", value: `${resumo.cotados} de ${convite.itens.length}` },
              ...(resumo.total ? [{ label: "Total", value: `R$ ${emReais(resumo.total)}` }] : []),
            ]}
          />
        </Card>
        <div>
          <Button
            variant="secondary"
            icon="download-simple"
            onClick={() => baixarNoNavegador(`comprovante-${recibo.protocolo}.txt`, "text/plain;charset=utf-8", `\uFEFF${comprovante}`)}
          >
            Baixar comprovante
          </Button>
        </div>
      </div>
    );
  }

  return (
    <>
      <PageHead title="Responder cotação" desc={`${convite.orgao}. Responda até ${instanteDeBrasilia(convite.expira_em)} (Brasília).`} />
      <Stepper steps={ETAPAS.map((label) => ({ label }))} current={etapa} onStepClick={(i) => !enviando && ir(i)} ariaLabel="Etapas da resposta" />
      <form onSubmit={avancar} className="grid gap-6">
        <h2 ref={titulo} tabIndex={-1} className="text-[length:var(--gc-fs-xl)] font-[number:var(--weight-semibold)] outline-none">
          <span className="gc-sr-only">Etapa {etapa + 1} de 5: </span>
          {ETAPAS[etapa]}
        </h2>

        {etapa === 0 && (
          <>
            <Card>
              <DataList
                items={[
                  { label: "Órgão", value: convite.orgao },
                  { label: "Empresa convidada", value: convite.fornecedor },
                  { label: "Solicitação", value: convite.solicitacao },
                  { label: "Prazo", value: `${instanteDeBrasilia(convite.expira_em)} (Brasília)` },
                  { label: "Itens pedidos", value: String(convite.itens.length) },
                ]}
              />
            </Card>
            {achado && <Alert variant="info" compact>Recuperamos o rascunho guardado neste navegador. O PDF precisa ser anexado de novo.</Alert>}
            <Alert variant="neutral" title="Tenha em mãos">
              O CNPJ da empresa, os preços e a proposta assinada em PDF, de até 5 MB. O PDF é obrigatório.
            </Alert>
            <Checkbox
              label="Guardar rascunho neste navegador"
              description="Só neste aparelho, sem o PDF e sem o endereço do convite. Não use em computador compartilhado. Some ao enviar."
              checked={guardar}
              onChange={(e) => mudarRascunho(e.target.checked)}
            />
          </>
        )}

        {etapa === 1 && (
          <Card>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="CNPJ da empresa" htmlFor="cnpj" required help="O mesmo para o qual o convite foi enviado.">
                <Input {...dado("cnpj")} required minLength={14} maxLength={20} autoComplete="off" aria-describedby="cnpj-ajuda" />
              </Field>
              <Field label="Razão social" htmlFor="razao">
                <Input id="razao" value={convite.fornecedor} readOnly />
              </Field>
              <Field label="Seu nome" htmlFor="respondente" required>
                <Input {...dado("respondente")} required minLength={3} maxLength={200} autoComplete="name" />
              </Field>
              <Field label="Seu cargo" htmlFor="cargo" required>
                <Input {...dado("cargo")} required minLength={2} maxLength={120} autoComplete="organization-title" />
              </Field>
              <Field label="E-mail" htmlFor="email" required>
                <Input {...dado("email")} type="email" required maxLength={200} autoComplete="email" />
              </Field>
              <Field label="Telefone" htmlFor="telefone" optional>
                <Input {...dado("telefone")} type="tel" maxLength={40} autoComplete="tel" />
              </Field>
            </div>
          </Card>
        )}

        {etapa === 2 && (
          <>
            <Card title="Preço de uma unidade" subtitle="Com impostos e frete. Deixe em branco, ou marque como não cotado, o que não fornece." divided>
              <div className="grid gap-6">
                <PlanilhaDoFornecedor segredo={segredo} itens={convite.itens} precos={precos} aplicar={(novos) => {
                    setPrecos(novos);
                    setErros({});
                    setErro(null);
                  }} />
                <CamposDePreco
                  itens={convite.itens}
                  precos={precos}
                  erros={erros}
                  mudar={(id, p) => {
                    setPrecos((x) => ({ ...x, [id]: p }));
                    setErros(({ [id]: _, ...resto }) => resto);
                    setErro(null);
                  }}
                />
              </div>
            </Card>
            <p role="status">
              {resumo.cotados} de {convite.itens.length} itens com preço.
              {resumo.total && (
                <>
                  {" "}
                  Total: <strong className="gc-num">R$ {emReais(resumo.total)}</strong>
                </>
              )}
            </p>
          </>
        )}

        {etapa === 3 && (
          <Card>
            <div className="grid gap-5">
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="Proposta válida até" htmlFor="valida_ate" required>
                  <Input {...dado("valida_ate")} type="date" required />
                </Field>
              </div>
              <Field label="Condições de entrega e pagamento" htmlFor="condicoes" optional>
                <Textarea {...dado("condicoes")} rows={3} maxLength={1000} />
              </Field>
              <FileUpload
                title="Arraste a proposta assinada ou"
                action="escolha o arquivo"
                hint="Obrigatório. PDF sem senha, até 5 MB"
                accept=".pdf,application/pdf"
                multiple={false}
                inputLabel="Proposta assinada em PDF"
                files={pdf ? [{ name: pdf.name, meta: `${Math.max(1, Math.round(pdf.size / 1024))} KB`, icon: "file-pdf" }] : []}
                onFiles={([arquivo]) => {
                  if (!arquivo) return;
                  setPdf(arquivo);
                  setErro(defeitoDoPdf(arquivo));
                }}
                onRemove={() => setPdf(null)}
              />
              <p className="text-secundario">Ao enviar, o sistema registra que recebeu o arquivo. Quem confere a assinatura é o órgão.</p>
            </div>
          </Card>
        )}

        {etapa === 4 && (
          <>
            {resumo.naoCotados.length > 0 && (
              <Alert variant="warning" title={`Resposta parcial: ${resumo.naoCotados.length} de ${convite.itens.length} itens sem preço`}>
                Os itens sem preço vão como não cotados.
              </Alert>
            )}
            <Card title="Sua proposta" divided>
              <DataList
                items={[
                  { label: "Empresa", value: convite.fornecedor },
                  { label: "CNPJ", value: empresa.cnpj },
                  { label: "Quem responde", value: `${empresa.respondente}, ${empresa.cargo}` },
                  { label: "Contato", value: [empresa.email, empresa.telefone].filter(Boolean).join(", ") },
                  { label: "Válida até", value: empresa.valida_ate.split("-").reverse().join("/") },
                  { label: "Arquivo", value: pdf?.name },
                ]}
              />
            </Card>
            <TableContainer>
              <DataTable
                caption="Itens da proposta"
                rows={convite.itens}
                minWidth="calc(var(--space-16) * 9)"
                columns={[
                  { key: "numero", label: "Item" },
                  { key: "descricao", label: "Descrição", render: (i) => <span className="wrap-anywhere">{i.descricao}</span> },
                  { key: "quantidade", label: "Quantidade", render: (i) => (i.quantidade ? `${quantidadeLida(i.quantidade)} ${i.unidade}` : i.unidade) },
                  {
                    key: "valor",
                    label: "Preço",
                    align: "right",
                    render: (i) => {
                      const valor = precos[i.id]?.naoCotado ? null : valorDigitado(precos[i.id]?.valor ?? "");
                      return valor ? <span className="gc-num whitespace-nowrap">R$ {emReais(valor)}</span> : "Não cotado";
                    },
                  },
                  {
                    key: "total",
                    label: "Total",
                    align: "right",
                    render: (i) => {
                      const total = totalDoItem(i, precos[i.id]);
                      return total && <span className="gc-num whitespace-nowrap">R$ {emReais(total)}</span>;
                    },
                  },
                ]}
              />
            </TableContainer>
            {resumo.total && (
              <p>
                Total da proposta: <strong className="gc-num">R$ {emReais(resumo.total)}</strong>
              </p>
            )}
            <Checkbox
              label="Confirmo que estes preços são os da proposta assinada e que respondo pela empresa."
              checked={confirmado}
              onChange={(e) => setConfirmado(e.target.checked)}
            />
          </>
        )}

        <div aria-live="assertive">{erro && <Alert variant="error" title={erro} />}</div>
        <div className="flex flex-wrap justify-between gap-3">
          {etapa > 0 ? (
            <Button variant="ghost" size="lg" icon="arrow-left" onClick={() => ir(etapa - 1)} disabled={enviando}>
              Voltar
            </Button>
          ) : (
            <span />
          )}
          <Button type="submit" size="lg" loading={enviando} disabled={etapa === 4 && !confirmado}>
            {etapa < 4 ? "Continuar" : enviando ? "Enviando" : "Enviar cotação"}
          </Button>
        </div>
      </form>
    </>
  );
}
