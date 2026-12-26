"use client";

import { useState, useTransition, type FormEvent } from "react";

import { cancelarConvite, criarConvite, decidirPreco, type EstadoDoConvite } from "@/app/app/precos/externa";
import { dataCurta } from "@/components/precos";
import { emReais } from "@/components/valor-digitado";
import { Alert, Badge, Button, Checkbox, Dialog, Field, Input, Textarea, type BadgeVariant } from "@/design-system";
import type { ConviteDeCotacao } from "@/lib/api";

type Item = { id: string; numero: number; descricao: string; semPreco: boolean };
type Ato = { tipo: "aceita" | "recusada" | "cancelar"; id: string; titulo: string };

const SITUACAO: Record<ConviteDeCotacao["situacao"], [string, BadgeVariant]> = {
  aguardando: ["Aguardando resposta", "info"],
  vencido: ["Prazo vencido", "neutral"],
  cancelado: ["Cancelado", "neutral"],
  respondido: ["Respondido", "success"],
};
const DECISAO: Record<string, [string, BadgeVariant]> = {
  pendente: ["Pendente de avaliação humana", "warning"],
  aceita: ["Aceito na cesta", "success"],
  recusada: ["Recusado", "neutral"],
};

/** Convites a fornecedores e a decisão de cada preço recebido (Lei 14.133, art. 23, § 1º, IV). */
export function CotacaoExterna({
  pesquisa,
  itens,
  convites,
  podeAlterar,
}: {
  pesquisa: string;
  itens: Item[];
  convites: ConviteDeCotacao[];
  podeAlterar: boolean;
}) {
  const [ato, setAto] = useState<Ato | null>(null);
  return (
    <div className="grid gap-5" data-testid="cotacao-externa">
      {convites.length === 0 && (
        <p className="text-secundario">Nenhum fornecedor convidado. A lei pede no mínimo três na pesquisa direta.</p>
      )}
      {convites.map((c) => (
        <article key={c.id} className="grid gap-3 border-b border-linha pb-4 last:border-0" data-testid="convite">
          <div className="flex flex-wrap items-center gap-3">
            <h3 className="wrap-anywhere font-[number:var(--weight-medium)]">{c.fornecedor}</h3>
            <Badge size="sm" variant={SITUACAO[c.situacao][1]}>
              {SITUACAO[c.situacao][0]}
            </Badge>
            {c.situacao === "aguardando" && podeAlterar && (
              <Button variant="link" size="sm" onClick={() => setAto({ tipo: "cancelar", id: c.id, titulo: `Cancelar o convite de ${c.fornecedor}` })}>
                Cancelar convite
              </Button>
            )}
            {c.anexo_nome && c.resposta_id && (
              <Button variant="link" size="sm" icon="download-simple" href={`/app/precos/respostas/${c.resposta_id}/anexo`}>
                Baixar proposta
              </Button>
            )}
          </div>
          <p className="text-[length:var(--gc-fs-sm)] text-secundario">
            {c.situacao === "respondido"
              ? `Protocolo ${c.protocolo}, por ${c.respondente}, em ${dataCurta(c.recebida_em)}`
              : `${c.itens} ${c.itens === 1 ? "item" : "itens"}, prazo até ${dataCurta(c.expira_em)}`}
          </p>
          {c.precos.length > 0 && (
            <ul className="grid gap-3">
              {c.precos.map((p) => (
                <li key={p.id} className="flex flex-wrap items-center justify-between gap-3" data-testid="preco-recebido">
                  <span className="min-w-0 flex-1 wrap-anywhere">
                    <span className="gc-mono text-secundario">{p.numero}</span> {p.descricao}
                    <span className="block text-[length:var(--gc-fs-sm)] text-secundario">
                      {[`válida até ${dataCurta(p.valida_ate)}`, p.marca && `marca ${p.marca}`, p.observacao, p.motivo && `motivo: ${p.motivo}`]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </span>
                  <strong className="gc-num">
                    R$ {emReais(p.valor_unitario)} / {p.unidade}
                  </strong>
                  <Badge size="sm" variant={DECISAO[p.decisao][1]}>
                    {DECISAO[p.decisao][0]}
                  </Badge>
                  {p.decisao === "pendente" && podeAlterar && (
                    <span className="flex gap-2">
                      <Button variant="secondary" size="sm" onClick={() => setAto({ tipo: "aceita", id: p.id, titulo: `Aceitar o preço do item ${p.numero}` })}>
                        Aceitar
                      </Button>
                      <Button variant="ghost" size="sm" onClick={() => setAto({ tipo: "recusada", id: p.id, titulo: `Recusar o preço do item ${p.numero}` })}>
                        Recusar
                      </Button>
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </article>
      ))}
      {podeAlterar && <NovoConvite pesquisa={pesquisa} itens={itens} />}
      {ato && <DialogoDoAto key={ato.id + ato.tipo} pesquisa={pesquisa} ato={ato} fechar={() => setAto(null)} />}
    </div>
  );
}


function DialogoDoAto({ pesquisa, ato, fechar }: { pesquisa: string; ato: Ato; fechar: () => void }) {
  const [erro, setErro] = useState<string | null>(null);
  const [enviando, iniciar] = useTransition();
  function confirmar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    const motivo = String(new FormData(evento.currentTarget).get("motivo") ?? "").trim();
    iniciar(async () => {
      const r =
        ato.tipo === "cancelar" ? await cancelarConvite(pesquisa, ato.id, motivo) : await decidirPreco(pesquisa, ato.id, ato.tipo, motivo);
      if (r.erro) setErro(r.erro);
      else fechar();
    });
  }
  return (
    <Dialog
      open
      onClose={fechar}
      title={ato.titulo}
      description={
        ato.tipo === "aceita"
          ? "O preço entra na cesta do item e o preço estimado é recalculado. A decisão não se desfaz aqui."
          : ato.tipo === "recusada"
            ? "O preço fica registrado, fora da cesta. A decisão não se desfaz aqui."
            : "O endereço enviado deixa de funcionar."
      }
    >
      <form onSubmit={confirmar} className="grid gap-4">
        <Field label="Motivo" htmlFor="motivo" required>
          <Textarea id="motivo" name="motivo" rows={3} required minLength={5} maxLength={1000} />
        </Field>
        <div aria-live="assertive">{erro && <Alert variant="error" compact>{erro}</Alert>}</div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={fechar}>
            Voltar
          </Button>
          <Button type="submit" loading={enviando}>
            Confirmar
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function NovoConvite({ pesquisa, itens }: { pesquisa: string; itens: Item[] }) {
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
