"use client";

import { useState, useTransition, type FormEvent } from "react";

import { cancelarConvite, criarConvite, type EstadoDoConvite } from "@/app/app/precos/externa";
import { instanteDeBrasilia } from "@/components/data";
import { Alert, Badge, Button, Checkbox, DataTable, Dialog, Field, Input, TableContainer, Textarea } from "@/design-system";
import type { ConviteDeCotacao } from "@/lib/api";

import { ORIGENS, SITUACAO } from "./cotacoes-url";
import { cnpjFormatado } from "./proposta";

type Item = { id: string; numero: number; descricao: string; semPreco: boolean };

/** Cotações da pesquisa: uma linha por fornecedor, com a próxima ação à vista. */
export function ListaDeFornecedores({
  pesquisa,
  convites,
  podeAlterar,
}: {
  pesquisa: string;
  convites: ConviteDeCotacao[];
  podeAlterar: boolean;
}) {
  const [cancelar, setCancelar] = useState<ConviteDeCotacao | null>(null);
  const abrir = (c: ConviteDeCotacao) => `/app/precos/${pesquisa}/fornecedores/${c.id}`;
  return (
    <>
      <TableContainer>
        <DataTable
          stack
          caption="Cotações com fornecedores"
          minWidth="calc(var(--space-16) * 14)"
          rows={convites.map((c) => ({ ...c, _attention: c.situacao === "pendente" }))}
          columns={[
            {
              key: "fornecedor",
              label: "Fornecedor",
              render: (c) => (
                <span className="wrap-anywhere" data-testid="cotacao">
                  <span className="font-[number:var(--weight-medium)]">{c.fornecedor}</span>
                  <span className="gc-table__sub">{cnpjFormatado(c.cnpj)}</span>
                </span>
              ),
            },
            { key: "origem", label: "Origem", render: (c) => ORIGENS.find((o) => o.value === c.origem)?.label },
            { key: "solicitacao", label: "Solicitação", render: (c) => <span className="wrap-anywhere">{c.solicitacao}</span> },
            { key: "cotados", label: "Itens respondidos", render: (c) => (c.protocolo ? `${c.cotados} de ${c.itens}` : `0 de ${c.itens}`) },
            {
              key: "expira_em",
              label: "Prazo",
              render: (c) =>
                c.recebida_em ? (
                  <>
                    Recebida
                    <span className="gc-table__sub">{instanteDeBrasilia(c.recebida_em)}</span>
                  </>
                ) : (
                  instanteDeBrasilia(c.expira_em)
                ),
            },
            {
              key: "situacao",
              label: "Análise",
              render: (c) => (
                <>
                  <Badge size="sm" variant={SITUACAO[c.situacao].cor}>
                    {SITUACAO[c.situacao].rotulo}
                  </Badge>
                  {c.cotados > 0 && c.pendentes < c.cotados && (
                    <span className="gc-table__sub">
                      {c.aceitos} aceitos, {c.recusados} recusados{c.pendentes > 0 && `, ${c.pendentes} pendentes`}
                    </span>
                  )}
                </>
              ),
            },
            {
              key: "acao",
              label: "Ação",
              render: (c) => (
                <span className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    variant={c.situacao === "pendente" && podeAlterar ? "primary" : "secondary"}
                    href={abrir(c)}
                    aria-label={`${c.situacao === "pendente" && podeAlterar ? "Analisar" : c.protocolo ? "Ver resposta de" : "Ver detalhes de"} ${c.fornecedor}`}
                  >
                    {c.situacao === "pendente" && podeAlterar ? "Analisar" : c.protocolo ? "Ver resposta" : "Ver detalhes"}
                  </Button>
                  {c.situacao === "aguardando" && podeAlterar && (
                    <Button size="sm" variant="ghost" onClick={() => setCancelar(c)}>
                      Cancelar convite
                    </Button>
                  )}
                </span>
              ),
            },
          ]}
        />
      </TableContainer>
      {cancelar && <CancelarConvite key={cancelar.id} pesquisa={pesquisa} convite={cancelar} fechar={() => setCancelar(null)} />}
    </>
  );
}

function CancelarConvite({ pesquisa, convite, fechar }: { pesquisa: string; convite: ConviteDeCotacao; fechar: () => void }) {
  const [erro, setErro] = useState<string | null>(null);
  const [enviando, iniciar] = useTransition();
  function confirmar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    const motivo = String(new FormData(evento.currentTarget).get("motivo") ?? "").trim();
    iniciar(async () => {
      try {
        const r = await cancelarConvite(pesquisa, convite.id, motivo);
        if (r.erro) setErro(r.erro);
        else fechar();
      } catch {
        setErro("A conexão caiu. Tente de novo.");
      }
    });
  }
  return (
    <Dialog open onClose={enviando ? undefined : fechar} title={`Cancelar o convite de ${convite.fornecedor}`} description="O endereço enviado deixa de funcionar.">
      <form onSubmit={confirmar} className="grid gap-4">
        <Field label="Motivo" htmlFor="motivo" required>
          <Textarea id="motivo" name="motivo" rows={3} required minLength={5} maxLength={1000} />
        </Field>
        <div aria-live="assertive">{erro && <Alert variant="error" compact>{erro}</Alert>}</div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={fechar} disabled={enviando}>
            Voltar
          </Button>
          <Button type="submit" variant="danger" loading={enviando}>
            Cancelar convite
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** O endereço do convite aparece uma vez; quem o manda ao fornecedor é o servidor. */
export function NovoConvite({ pesquisa, itens }: { pesquisa: string; itens: Item[] }) {
  const [estado, setEstado] = useState<EstadoDoConvite>({ erro: null, endereco: null });
  const [enviando, iniciar] = useTransition();
  // Sem reset automático: ver `resposta-fornecedor.tsx`.
  function criar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    const form = new FormData(evento.currentTarget);
    iniciar(async () => setEstado(await criarConvite(pesquisa, form)));
  }
  if (estado.endereco) {
    return (
      <Alert variant="success" title="Convite criado. Copie o endereço agora: ele não aparece de novo.">
        <span className="gc-mono break-all" data-testid="endereco-do-convite">
          {estado.endereco}
        </span>
        <span className="mt-2 block">
          O sistema não envia mensagem. Mande o endereço ao fornecedor pelo e-mail ou ofício que você informou.
        </span>
      </Alert>
    );
  }
  return (
    <details data-testid="novo-convite">
      <summary className="cursor-pointer text-[length:var(--gc-fs-sm)] font-[number:var(--weight-medium)] text-acento">
        Convidar fornecedor
      </summary>
      <form onSubmit={criar} className="mt-4 grid gap-5">
        <div className="grid gap-5 sm:grid-cols-2">
          <Field label="Razão social" htmlFor="fornecedor" required>
            <Input id="fornecedor" name="fornecedor" required minLength={2} maxLength={200} autoComplete="off" />
          </Field>
          <Field label="CNPJ do fornecedor" htmlFor="cnpj" required>
            <Input id="cnpj" name="cnpj" required maxLength={20} inputMode="numeric" autoComplete="off" />
          </Field>
          <Field label="Solicitação formal" htmlFor="solicitacao" required>
            <Input id="solicitacao" name="solicitacao" required minLength={5} maxLength={300} placeholder="Ex.: Ofício nº 12/2026" />
          </Field>
          <Field label="Prazo para responder, em dias" htmlFor="prazo_dias" required>
            <Input id="prazo_dias" name="prazo_dias" type="number" required min={1} max={60} defaultValue={10} />
          </Field>
        </div>
        <Field label="Por que este fornecedor" htmlFor="justificativa" required>
          <Textarea id="justificativa" name="justificativa" rows={2} required minLength={15} maxLength={2000} />
        </Field>
        <fieldset className="grid max-h-80 gap-2 overflow-y-auto border border-linha p-3">
          <legend className="px-1 text-[length:var(--gc-fs-sm)]">Itens pedidos (já marcados: os sem preço)</legend>
          {itens.map((i) => (
            <Checkbox key={i.id} name="itens" value={i.id} defaultChecked={i.semPreco} label={`${i.numero}. ${i.descricao}`} />
          ))}
        </fieldset>
        <div aria-live="assertive">{estado.erro && <Alert variant="error" title={estado.erro} />}</div>
        <div>
          <Button type="submit" loading={enviando}>
            Criar convite
          </Button>
        </div>
      </form>
    </details>
  );
}
