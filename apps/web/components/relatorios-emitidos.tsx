"use client";

import { useActionState, useState, useTransition } from "react";

import { definirAcesso, revogarRelatorio, type EstadoDoEmitido } from "@/app/app/precos/emitidos/acoes";
import { momento, SITUACAO, TIPO_DE_RELATORIO } from "@/components/verificacao";
import { Alert, Badge, Button, buttonClasses, Dialog, Field, Icon, TableContainer, Textarea } from "@/design-system";
import type { HistoricoDeEmissoes, RelatorioEmitido } from "@/lib/api";

const NADA: EstadoDoEmitido = { erro: null, ok: null };

/** Tudo que já saiu desta cotação, em qualquer versão, com o código que o público consulta. */
export function RelatoriosEmitidos({ pesquisa, historico }: { pesquisa: string; historico: HistoricoDeEmissoes }) {
  const [aviso, setAviso] = useState<EstadoDoEmitido>(NADA);
  const [alvo, setAlvo] = useState<{ ato: "revogar" | "liberar"; r: RelatorioEmitido } | null>(null);
  const [mudando, iniciar] = useTransition();

  function acesso(r: RelatorioEmitido, publico: boolean) {
    setAlvo(null);
    iniciar(async () => setAviso(await definirAcesso(pesquisa, r.id, publico)));
  }

  return (
    <section aria-labelledby="titulo-emitidos" className="gc-card" data-testid="secao-emitidos">
      <div className="gc-card__header gc-card__header--divided">
        <div className="gc-card__titles">
          <h2 id="titulo-emitidos" className="gc-card__title">
            Relatórios emitidos
          </h2>
          <p className="gc-card__subtitle">
            Todas as versões da cotação. Quem recebe o documento confere a situação pelo código ou pelo QR Code.
          </p>
        </div>
      </div>
      <div className="gc-card__body grid gap-3">
        {aviso.erro && <Alert variant="error" compact>{aviso.erro}</Alert>}
        {aviso.ok && <Alert variant="success" compact>{aviso.ok}</Alert>}
        <TableContainer>
          <table className="gc-table">
            <thead>
              <tr>
                <th scope="col">Nº</th>
                <th scope="col">Relatório</th>
                <th scope="col">Emissão</th>
                <th scope="col">Situação</th>
                <th scope="col">Ações</th>
              </tr>
            </thead>
            <tbody>
              {historico.itens.map((r) => (
                <tr key={r.id} data-testid="relatorio-emitido">
                  <td className="gc-num">{r.numero}</td>
                  <td>
                    {TIPO_DE_RELATORIO[r.tipo] ?? r.tipo} ({r.formato.toUpperCase()})
                    <a className="gc-table__sub gc-mono" href={`/verificar/${r.codigo}`} target="_blank" rel="noreferrer">
                      {r.codigo}
                    </a>
                  </td>
                  <td>
                    {momento(r.emitido_em)}
                    <span className="gc-table__sub">
                      {r.emitido_por}, versão {r.versao}
                    </span>
                  </td>
                  <td>
                    <Badge variant={SITUACAO[r.situacao].variante} icon={SITUACAO[r.situacao].icone} size="sm">
                      {SITUACAO[r.situacao].rotulo}
                    </Badge>
                    <span className="gc-table__sub">
                      {r.motivo_revogacao ?? (r.acesso_publico ? "Download público" : "Download restrito")}
                    </span>
                  </td>
                  <td>
                    <span className="flex flex-wrap gap-2">
                      <a
                        className={buttonClasses({ variant: "secondary", size: "sm" })}
                        href={`/app/precos/emitidos/${r.id}/arquivo`}
                        download
                        aria-label={`Baixar o original nº ${r.numero}`}
                      >
                        <Icon name="download-simple" />
                        Original
                      </a>
                      {historico.pode_gerir && r.situacao !== "revogado" && (
                        <>
                          <Button
                            variant="subtle"
                            size="sm"
                            disabled={mudando}
                            onClick={() => (r.acesso_publico ? acesso(r, false) : setAlvo({ ato: "liberar", r }))}
                          >
                            {r.acesso_publico ? "Restringir download" : "Liberar download"}
                          </Button>
                          <Button variant="danger-subtle" size="sm" onClick={() => setAlvo({ ato: "revogar", r })}>
                            Revogar
                          </Button>
                        </>
                      )}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableContainer>
      </div>

      {alvo?.ato === "liberar" && (
        <Dialog
          title="Liberar o arquivo para o público?"
          description="Quem tiver o código poderá baixar o relatório inteiro, com itens, preços e fornecedores. Confira se a pesquisa já pode ser divulgada."
          icon="warning"
          tone="warning"
          onClose={() => setAlvo(null)}
          footer={
            <>
              <Button variant="secondary" onClick={() => setAlvo(null)}>
                Cancelar
              </Button>
              <Button onClick={() => acesso(alvo.r, true)}>Liberar download</Button>
            </>
          }
        />
      )}
      {alvo?.ato === "revogar" && (
        <Revogacao pesquisa={pesquisa} r={alvo.r} fechar={() => setAlvo(null)} avisar={setAviso} />
      )}
    </section>
  );
}

function Revogacao({
  pesquisa,
  r,
  fechar,
  avisar,
}: {
  pesquisa: string;
  r: RelatorioEmitido;
  fechar: () => void;
  avisar: (e: EstadoDoEmitido) => void;
}) {
  const [estado, acao, enviando] = useActionState<EstadoDoEmitido, FormData>(async (anterior, form) => {
    const novo = await revogarRelatorio(pesquisa, r.id, anterior, form);
    if (novo.ok) {
      avisar(novo);
      fechar();
    }
    return novo;
  }, NADA);
  return (
    <Dialog
      title={`Revogar o relatório nº ${r.numero}?`}
      description="A revogação não pode ser desfeita. O registro continua no histórico, e quem consultar o código verá que o documento foi revogado."
      icon="prohibit"
      tone="danger"
      onClose={enviando ? undefined : fechar}
    >
      <form action={acao} className="grid gap-4">
        <Field
          label="Motivo"
          htmlFor="motivo-revogacao"
          required
          error={estado.erro ?? undefined}
          help="Fica na trilha interna; não aparece na consulta pública."
        >
          <Textarea id="motivo-revogacao" name="motivo" rows={3} minLength={5} maxLength={500} required autoFocus />
        </Field>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="secondary" onClick={fechar} disabled={enviando}>
            Cancelar
          </Button>
          <Button type="submit" variant="danger" loading={enviando}>
            Revogar relatório
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
