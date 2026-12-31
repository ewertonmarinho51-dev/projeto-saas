"use client";

import { useState, useTransition } from "react";

import { baixarPlanilha, lerPlanilha, type PlanilhaLida } from "@/app/cotar/acoes";
import { Alert, Button, DataTable, FileUpload, TableContainer } from "@/design-system";

import { conflitos, VAZIO, type ItemPedido, type Precos } from "./proposta";
import { baixarNoNavegador } from "./baixar-no-navegador";
import { emReais } from "./valor-digitado";

const XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const SEM_CONEXAO = "A conexão caiu. Nada foi perdido: tente de novo.";

/** Modelo com só o preço editável, prévia por item e aplicação confirmada. */
export function PlanilhaDoFornecedor({
  segredo,
  itens,
  precos,
  aplicar,
}: {
  segredo: string;
  itens: ItemPedido[];
  precos: Precos;
  aplicar: (novos: Precos) => void;
}) {
  const [lida, setLida] = useState<{ nome: string; dados: PlanilhaLida } | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [aviso, setAviso] = useState("");
  const [baixando, baixar] = useTransition();
  const [lendo, ler] = useTransition();

  const pedirModelo = () =>
    baixar(async () => {
      setErro(null);
      try {
        const { dados, erro: falha } = await baixarPlanilha(segredo);
        if (dados) baixarNoNavegador("proposta-de-precos.xlsx", XLSX, Uint8Array.from(atob(dados), (c) => c.charCodeAt(0)));
        setErro(falha);
      } catch {
        setErro(SEM_CONEXAO);
      }
    });
  const escolher = (arquivo: File | undefined) => {
    if (!arquivo || lendo) return;
    const form = new FormData();
    form.set("segredo", segredo);
    form.set("planilha", arquivo);
    setLida(null);
    setAviso("");
    ler(async () => {
      setErro(null);
      try {
        const { dados, erro: falha } = await lerPlanilha(form);
        if (dados) setLida({ nome: arquivo.name, dados });
        setErro(falha);
      } catch {
        setErro(SEM_CONEXAO);
      }
    });
  };

  const porId = new Map(itens.map((i) => [i.id, i]));
  const mudam = new Set(lida ? conflitos(lida.dados.precos, precos) : []);
  const validos = lida?.dados.precos ?? [];
  const confirmar = () => {
    const novos = { ...precos };
    for (const p of validos) novos[p.item_id] = { ...(precos[p.item_id] ?? VAZIO), valor: emReais(p.valor_unitario), naoCotado: false };
    aplicar(novos);
    setLida(null);
    setAviso(`${validos.length} ${validos.length === 1 ? "preço aplicado" : "preços aplicados"}. Confira abaixo antes de continuar.`);
  };

  return (
    <details data-testid="planilha">
      <summary className="cursor-pointer text-[length:var(--gc-fs-sm)] font-[number:var(--weight-medium)] text-acento">
        Preencher por planilha
      </summary>
      <div className="mt-4 grid gap-4">
        <p className="text-secundario">
          Baixe o modelo, preencha só a coluna de preço e envie aqui. Planilha com fórmula, macro ou linha alterada é recusada.
        </p>
        <div>
          <Button variant="secondary" icon="download-simple" onClick={pedirModelo} loading={baixando}>
            Baixar modelo
          </Button>
        </div>
        <FileUpload
          title="Arraste a planilha preenchida ou"
          action="escolha o arquivo"
          hint="XLSX, até 1 MB"
          accept=".xlsx"
          multiple={false}
          inputLabel="Planilha preenchida"
          onFiles={(f) => escolher(f[0])}
        />
        <div role="status">
          {lendo && "Conferindo a planilha"}
          {aviso && <Alert variant="success" compact>{aviso}</Alert>}
        </div>
        {erro && <Alert variant="error" title={erro} />}
        {lida && (
          <div className="grid gap-4" data-testid="previa-da-planilha">
            <Alert variant={lida.dados.erros.length > 0 ? "warning" : "info"} title={`Prévia de ${lida.nome}`}>
              {validos.length} com preço, {lida.dados.nao_cotados.length} em branco, {lida.dados.erros.length} com erro. Nada foi
              aplicado ainda.
              {mudam.size > 0 && ` ${mudam.size} ${mudam.size === 1 ? "troca" : "trocam"} o que você já digitou.`}
            </Alert>
            {lida.dados.erros.length > 0 && (
              <ul className="grid gap-1 text-[length:var(--gc-fs-sm)]" aria-label="Erros da planilha">
                {lida.dados.erros.slice(0, 50).map((e, i) => (
                  <li key={i}>
                    Linha {e.linha}
                    {e.numero ? `, item ${e.numero}` : ""}: {e.mensagem}
                  </li>
                ))}
                {lida.dados.erros.length > 50 && <li>E mais {lida.dados.erros.length - 50}.</li>}
              </ul>
            )}
            {validos.length > 0 && (
              <TableContainer>
                <DataTable
                  compact
                  caption="Preços lidos da planilha"
                  rowKey="item_id"
                  rows={validos}
                  columns={[
                    { key: "numero", label: "Item", render: (p) => <span className="gc-num">{porId.get(p.item_id)?.numero}</span> },
                    { key: "descricao", label: "Descrição", render: (p) => porId.get(p.item_id)?.descricao },
                    { key: "valor", label: "Preço", align: "right", render: (p) => <span className="gc-num">R$ {emReais(p.valor_unitario)}</span> },
                    {
                      key: "digitado",
                      label: "Já digitado",
                      render: (p) => (mudam.has(p.item_id) ? (precos[p.item_id]?.naoCotado ? "Não cotado" : precos[p.item_id]?.valor) : ""),
                    },
                  ]}
                />
              </TableContainer>
            )}
            <div className="flex flex-wrap gap-2">
              <Button onClick={confirmar} disabled={validos.length === 0}>
                Aplicar {validos.length} {validos.length === 1 ? "preço válido" : "preços válidos"}
              </Button>
              <Button variant="ghost" onClick={() => setLida(null)}>
                Descartar
              </Button>
            </div>
          </div>
        )}
      </div>
    </details>
  );
}
