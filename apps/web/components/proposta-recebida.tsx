"use client";

import { useEffect, useState, useTransition, type FormEvent } from "react";

import { conferirProposta, decidirPreco } from "@/app/app/precos/externa";
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  DataTable,
  Dialog,
  Field,
  ProgressBar,
  RadioGroup,
  TableContainer,
  Textarea,
  Toast,
  ToastStack,
} from "@/design-system";
import type { AssinaturaConferida, PrecoRecebido, PropostaRecebida } from "@/lib/api";

import { ASSINATURA } from "./cotacoes-url";
import { instanteDeBrasilia } from "./data";
import { dataCurta } from "./precos";
import { quantidadeLida } from "./proposta";
import { emReais } from "./valor-digitado";

const DECISAO = {
  pendente: ["Pendente", "warning"],
  aceita: ["Aceito na cesta", "success"],
  recusada: ["Recusado", "neutral"],
} as const;

type Ato = { decisao: "aceita" | "recusada"; precos: PrecoRecebido[] };

/** Conferência da proposta e decisão de cada preço. Aceitar exige conferir; recusar, não. */
export function AnaliseDaProposta({ proposta: p, podeAlterar }: { proposta: PropostaRecebida; podeAlterar: boolean }) {
  const [ato, setAto] = useState<Ato | null>(null);
  const [aviso, setAviso] = useState("");
  const conferida = p.conferencias[0];
  const aceitavel = !!conferida && conferida.assinatura !== "nao_localizada";
  const pendentes = p.precos.filter((x) => x.decisao === "pendente");

  useEffect(() => {
    if (!aviso) return;
    const t = setTimeout(() => setAviso(""), 6000);
    return () => clearTimeout(t);
  }, [aviso]);

  return (
    <>
      {podeAlterar && pendentes.length > 0 && p.resposta_id && (
        <Conferencia key={p.conferencias.length} pesquisa={p.pesquisa_id} resposta={p.resposta_id} conferida={conferida} avisar={setAviso} />
      )}
      <Card
        title="Preços recebidos"
        subtitle={p.total_cotado ? `Total da proposta: R$ ${emReais(p.total_cotado)}` : undefined}
        flush
        actions={
          podeAlterar &&
          pendentes.length > 0 && (
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="ghost" onClick={() => setAto({ decisao: "recusada", precos: pendentes })}>
                Recusar todos os pendentes
              </Button>
              <Button size="sm" onClick={() => setAto({ decisao: "aceita", precos: pendentes })} disabled={!aceitavel}>
                Aceitar todos os pendentes
              </Button>
            </div>
          )
        }
      >
        <TableContainer>
          <DataTable
            caption="Preços recebidos"
            minWidth="calc(var(--space-16) * 14)"
            rows={p.precos}
            columns={[
              {
                key: "descricao",
                label: "Item",
                render: (x) => (
                  <span className="wrap-anywhere" data-testid="preco-recebido">
                    <span className="gc-mono text-secundario">{x.numero}</span> {x.descricao}
                    <span className="gc-table__sub">
                      {[x.marca && `Marca ${x.marca}`, x.observacao, `Válida até ${dataCurta(x.valida_ate)}`].filter(Boolean).join(". ")}
                    </span>
                  </span>
                ),
              },
              {
                key: "quantidade",
                label: "Quantidade",
                render: (x) => (x.quantidade ? `${quantidadeLida(x.quantidade)} ${x.unidade_pedida}` : "Não informada"),
              },
              {
                key: "valor_unitario",
                label: "Preço",
                align: "right",
                render: (x) => (
                  <span className="gc-num whitespace-nowrap">
                    R$ {emReais(x.valor_unitario)} / {x.unidade}
                  </span>
                ),
              },
              {
                key: "total",
                label: "Total",
                align: "right",
                render: (x) => x.total && <span className="gc-num whitespace-nowrap">R$ {emReais(x.total)}</span>,
              },
              {
                key: "avisos",
                label: "Conferência",
                render: (x) =>
                  x.avisos.length === 0 ? (
                    <Badge size="sm" variant="success">
                      Confere com o pedido
                    </Badge>
                  ) : (
                    <span className="grid justify-items-start gap-1">
                      {x.avisos.map((a) => (
                        <Badge key={a} size="sm" variant="warning">
                          {a}
                        </Badge>
                      ))}
                    </span>
                  ),
              },
              {
                key: "decisao",
                label: "Decisão",
                render: (x) =>
                  x.decisao === "pendente" && podeAlterar ? (
                    <span className="flex gap-2">
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={!aceitavel}
                        onClick={() => setAto({ decisao: "aceita", precos: [x] })}
                        aria-label={`Aceitar item ${x.numero}`}
                      >
                        Aceitar
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setAto({ decisao: "recusada", precos: [x] })}
                        aria-label={`Recusar item ${x.numero}`}
                      >
                        Recusar
                      </Button>
                    </span>
                  ) : (
                    <>
                      <Badge size="sm" variant={DECISAO[x.decisao][1]}>
                        {DECISAO[x.decisao][0]}
                      </Badge>
                      {x.decidido_em && (
                        <span className="gc-table__sub">
                          {instanteDeBrasilia(x.decidido_em)}
                          {x.decidido_por_mim && ", por você"}
                          {x.motivo && `. ${x.motivo}`}
                        </span>
                      )}
                    </>
                  ),
              },
            ]}
          />
        </TableContainer>
      </Card>
      {ato && (
        <DialogoDaDecisao
          pesquisa={p.pesquisa_id}
          ato={ato}
          fechar={(feito) => {
            setAto(null);
            if (feito) setAviso(feito);
          }}
        />
      )}
      {aviso && (
        <ToastStack>
          <Toast title={aviso} onClose={() => setAviso("")} />
        </ToastStack>
      )}
    </>
  );
}

function Conferencia({
  pesquisa,
  resposta,
  conferida,
  avisar,
}: {
  pesquisa: string;
  resposta: string;
  conferida: PropostaRecebida["conferencias"][number] | undefined;
  avisar: (texto: string) => void;
}) {
  const [assinatura, setAssinatura] = useState<AssinaturaConferida | "">("");
  const [precos, setPrecos] = useState(false);
  const [avisos, setAvisos] = useState(false);
  const [erro, setErro] = useState<string | null>(null);
  const [enviando, iniciar] = useTransition();
  function registrar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    if (!assinatura) return;
    const observacao = String(new FormData(evento.currentTarget).get("observacao") ?? "").trim();
    iniciar(async () => {
      try {
        const r = await conferirProposta(pesquisa, resposta, assinatura, observacao);
        setErro(r.erro);
        if (!r.erro) avisar("Conferência registrada");
      } catch {
        setErro("A conexão caiu. Tente de novo.");
      }
    });
  }
  const formulario = (
    <form onSubmit={registrar} className="grid gap-4">
      <p className="text-secundario">
        Abra o PDF e diga o que viu. O sistema não valida certificado digital: registra a sua conferência, com o hash do arquivo.
      </p>
      <RadioGroup
        name="assinatura"
        legend="Assinatura no PDF"
        options={Object.entries(ASSINATURA).map(([value, label]) => ({ value, label }))}
        value={assinatura || null}
        onChange={(v) => setAssinatura(v as AssinaturaConferida)}
      />
      <Checkbox label="Os preços da tela são os do PDF" checked={precos} onChange={(e) => setPrecos(e.target.checked)} />
      <Checkbox label="Li os avisos de cada item" checked={avisos} onChange={(e) => setAvisos(e.target.checked)} />
      <Field label="Observação" htmlFor="observacao-conferencia" optional>
        <Textarea id="observacao-conferencia" name="observacao" rows={2} maxLength={1000} />
      </Field>
      <div aria-live="assertive">{erro && <Alert variant="error" compact>{erro}</Alert>}</div>
      <div>
        <Button type="submit" loading={enviando} disabled={!assinatura || !precos || !avisos}>
          Registrar conferência
        </Button>
      </div>
    </form>
  );
  return (
    <Card
      title={conferida ? "Proposta conferida" : "Conferir a proposta"}
      subtitle={
        conferida
          ? `${ASSINATURA[conferida.assinatura]}. ${instanteDeBrasilia(conferida.criado_em)}${conferida.por_mim ? ", por você" : ""}.`
          : "Necessário antes de aceitar. Recusar não depende disto."
      }
      divided
    >
      <div className="grid gap-4" data-testid="conferencia">
        {conferida?.assinatura === "nao_localizada" && (
          <Alert variant="warning" title="Sem assinatura, nenhum preço pode ser aceito">
            Peça ao fornecedor a proposta assinada, ou recuse.
          </Alert>
        )}
        {conferida ? (
          <details>
            <summary className="cursor-pointer text-[length:var(--gc-fs-sm)] font-[number:var(--weight-medium)] text-acento">Conferir de novo</summary>
            <div className="mt-4">{formulario}</div>
          </details>
        ) : (
          formulario
        )}
      </div>
    </Card>
  );
}

/** Um ou vários preços, um de cada vez: cada decisão é gravada e auditada sozinha. */
function DialogoDaDecisao({ pesquisa, ato, fechar }: { pesquisa: string; ato: Ato; fechar: (feito?: string) => void }) {
  const [erro, setErro] = useState<string | null>(null);
  const [feitos, setFeitos] = useState<string[]>([]);
  const [enviando, iniciar] = useTransition();
  const aceitar = ato.decisao === "aceita";
  const total = ato.precos.length;
  const nome = total === 1 ? `o preço do item ${ato.precos[0].numero}` : `${total} preços`;

  function confirmar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    if (enviando) return;
    const motivo = String(new FormData(evento.currentTarget).get("motivo") ?? "").trim();
    setErro(null);
    iniciar(async () => {
      const prontos = [...feitos];
      for (const p of ato.precos) {
        if (prontos.includes(p.id)) continue;
        let falha: string | null;
        try {
          falha = (await decidirPreco(pesquisa, p.id, ato.decisao, motivo)).erro;
        } catch {
          falha = "A conexão caiu.";
        }
        // Para no primeiro erro: os já decididos valem, e a tela diz quantos foram.
        if (falha) return setErro(total > 1 ? `Item ${p.numero}: ${falha}` : falha);
        prontos.push(p.id);
        setFeitos([...prontos]);
      }
      fechar(aceitar ? (total === 1 ? "Preço aceito" : `${total} preços aceitos`) : total === 1 ? "Preço recusado" : `${total} preços recusados`);
    });
  }

  return (
    <Dialog
      open
      onClose={enviando ? undefined : () => fechar()}
      title={`${aceitar ? "Aceitar" : "Recusar"} ${nome}`}
      description={
        aceitar
          ? "O preço entra na cesta do item e o preço estimado é recalculado. Aceitar não fixa o preço final."
          : "O preço fica registrado, fora da cesta. A decisão não se desfaz aqui."
      }
    >
      <form onSubmit={confirmar} className="grid gap-4">
        <Field label="Observação" htmlFor="motivo" optional>
          <Textarea id="motivo" name="motivo" rows={3} maxLength={1000} readOnly={enviando} />
        </Field>
        {total > 1 && (enviando || feitos.length > 0) && (
          <div role="status" className="grid gap-2">
            {feitos.length} de {total} registrados
            <ProgressBar value={(feitos.length / total) * 100} ariaLabel="Decisões registradas" />
          </div>
        )}
        <div aria-live="assertive">{erro && <Alert variant="error" compact>{erro}</Alert>}</div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => fechar()} disabled={enviando}>
            {feitos.length > 0 ? "Fechar" : "Voltar"}
          </Button>
          <Button type="submit" variant={aceitar ? "primary" : "danger"} loading={enviando}>
            {aceitar ? "Aceitar" : "Recusar"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
