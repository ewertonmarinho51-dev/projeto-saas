"use client";

import { Badge, Checkbox, Field, Input } from "@/design-system";

import { quantidadeLida, totalDoItem, VAZIO, type ItemPedido, type PrecoDigitado, type Precos } from "./proposta";
import { emReais } from "./valor-digitado";

/**
 * Um preço por item. Descrição, unidade e quantidade são texto: vêm do pedido
 * e não se alteram aqui. "Não cotado" é ausência de preço, dita às claras.
 */
export function CamposDePreco({
  itens,
  precos,
  erros,
  mudar,
}: {
  itens: ItemPedido[];
  precos: Precos;
  erros: Record<string, string>;
  mudar: (id: string, preco: PrecoDigitado) => void;
}) {
  return (
    <ul className="grid gap-6">
      {itens.map((i) => {
        const p = precos[i.id] ?? VAZIO;
        const total = totalDoItem(i, p);
        const erro = erros[i.id];
        const ajuda = erro ? `valor_${i.id}-erro` : i.quantidade ? `valor_${i.id}-ajuda` : undefined;
        return (
          <li key={i.id} className="grid gap-3 border-b border-linha pb-5 last:border-0 last:pb-0" data-testid="item-do-convite">
            <p className="wrap-anywhere" id={`item_${i.id}`}>
              <span className="gc-mono text-secundario">{i.numero}</span> {i.descricao}
            </p>
            <div className="grid gap-4 sm:grid-cols-3" role="group" aria-labelledby={`item_${i.id}`}>
              <Field
                label={i.unidade ? `Preço por ${i.unidade}` : "Preço da unidade"}
                htmlFor={`valor_${i.id}`}
                error={erro}
                help={i.quantidade ? `Quantidade: ${quantidadeLida(i.quantidade)} ${i.unidade}` : undefined}
              >
                <Input
                  id={`valor_${i.id}`}
                  value={p.naoCotado ? "" : p.valor}
                  onChange={(e) => mudar(i.id, { ...p, valor: e.target.value })}
                  disabled={p.naoCotado}
                  inputMode="decimal"
                  maxLength={30}
                  prefix="R$"
                  placeholder={p.naoCotado ? "Não cotado" : "Ex.: 12,34"}
                  autoComplete="off"
                  invalid={!!erro}
                  aria-describedby={ajuda}
                />
              </Field>
              <Field label="Marca" htmlFor={`marca_${i.id}`} optional>
                <Input
                  id={`marca_${i.id}`}
                  value={p.marca}
                  onChange={(e) => mudar(i.id, { ...p, marca: e.target.value })}
                  disabled={p.naoCotado}
                  maxLength={120}
                  autoComplete="off"
                />
              </Field>
              <Field label="Observação" htmlFor={`observacao_${i.id}`} optional>
                <Input
                  id={`observacao_${i.id}`}
                  value={p.observacao}
                  onChange={(e) => mudar(i.id, { ...p, observacao: e.target.value })}
                  disabled={p.naoCotado}
                  maxLength={1000}
                  autoComplete="off"
                />
              </Field>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Checkbox
                label="Não cotado"
                checked={p.naoCotado}
                onChange={(e) => mudar(i.id, { ...p, naoCotado: e.target.checked })}
                aria-describedby={`item_${i.id}`}
              />
              {total ? (
                <span>
                  Total do item: <strong className="gc-num">R$ {emReais(total)}</strong>
                </span>
              ) : (
                p.naoCotado && <Badge size="sm">Não cotado</Badge>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
