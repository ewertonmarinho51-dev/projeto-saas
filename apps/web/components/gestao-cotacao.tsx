"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Alert, Button, Card, Dialog, Field, Icon, Input, Select, Textarea } from "@/design-system";
import {
  arquivarPesquisa,
  buscarItem,
  concluirPesquisa,
  criarRevisao,
  desfazerRetirada,
  duplicarPesquisa,
  editarDados,
  editarItem,
  incluirItem,
  manterPreco,
  retirarItem,
  type EstadoDaGestao,
} from "@/app/app/precos/gestao";
import { useJob } from "@/components/acompanhar-job";
import { SEM_RESPOSTA, useAtoSeguro, useFormularioSeguro } from "@/components/formulario-seguro";
import { JANELA_PADRAO_DIAS, JANELAS_DA_BUSCA } from "@/components/precos";
import type { AlertaDePreco, ItemDePesquisa } from "@/lib/api";

const INICIAL: EstadoDaGestao = { erro: null, ok: null };

/**
 * `conferir`: o que dizer quando a resposta se perdeu (QA-02/QA-12) — por
 * exemplo, que repetir não duplica, porque o ato leva chave de idempotência.
 */
function Retorno({ estado, conferir }: { estado: EstadoDaGestao; conferir?: string }) {
  if (estado.erro) {
    return (
      <Alert variant="error" compact>
        {estado.erro}
        {conferir && estado.erro === SEM_RESPOSTA ? ` ${conferir}` : null}
      </Alert>
    );
  }
  if (estado.ok) return <Alert variant="success" compact>{estado.ok}</Alert>;
  return null;
}

const useAto = () => useAtoSeguro<EstadoDaGestao>(INICIAL);

// ---------------------------------------------------------------------------
// Cotação: duplicar e arquivar
// ---------------------------------------------------------------------------
export function GestaoDaPesquisa({ pesquisa, editavel }: { pesquisa: string; editavel: boolean }) {
  const [confirmar, setConfirmar] = useState(false);
  const ato = useAto();
  return (
    <div className="grid gap-2">
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" icon="copy" loading={ato.ocupado} onClick={() => ato.rodar(() => duplicarPesquisa(pesquisa))}>
          Duplicar
        </Button>
        {editavel && (
          <Button variant="ghost" icon="archive" onClick={() => setConfirmar(true)}>
            Arquivar
          </Button>
        )}
      </div>
      <Retorno
        estado={ato.estado}
        conferir="Antes de tentar de novo, confira na lista de pesquisas se a operação já foi concluída."
      />
      <Dialog
        open={confirmar}
        onClose={() => setConfirmar(false)}
        tone="warning"
        icon="archive"
        title="Arquivar a pesquisa"
        description="Arquivada, a pesquisa sai da lista de trabalho e não recebe mais alteração. Nada é apagado: itens, preços e a trilha continuam guardados."
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmar(false)}>
              Cancelar
            </Button>
            <Button
              loading={ato.ocupado}
              onClick={() => {
                setConfirmar(false);
                ato.rodar(() => arquivarPesquisa(pesquisa));
              }}
            >
              Arquivar
            </Button>
          </>
        }
      />
    </div>
  );
}

/** Data-base e responsável de uma pesquisa já criada. Não muda os preços. */
export function EditarDados({
  pesquisa,
  dataBase,
  responsavel,
}: {
  pesquisa: string;
  dataBase: string | null;
  responsavel: string;
}) {
  const [aberto, setAberto] = useState(false);
  // O mesmo envio seguro dos outros formulários (QA-02): resposta perdida
  // vira aviso ao lado, e o clique repetido não dispara dois envios.
  const { estado, enviando, props } = useFormularioSeguro<EstadoDaGestao>(async (anterior, form) => {
    const depois = await editarDados(pesquisa, anterior, form);
    if (depois.ok) setAberto(false);
    return depois;
  }, INICIAL);
  return (
    <div className="grid gap-2">
      <Button variant="secondary" icon="pencil-simple" onClick={() => setAberto(true)}>
        Editar dados
      </Button>
      {!aberto && estado.ok && <Retorno estado={estado} />}
      <Dialog
        open={aberto}
        onClose={() => setAberto(false)}
        icon="pencil-simple"
        title="Editar dados da pesquisa"
        description="Os preços não mudam. A alteração fica no histórico, com quem fez e o valor anterior."
        footer={
          <>
            <Button variant="ghost" onClick={() => setAberto(false)}>
              Cancelar
            </Button>
            <Button type="submit" form="editar-dados" loading={enviando}>
              Salvar dados
            </Button>
          </>
        }
      >
        <form id="editar-dados" {...props} className="grid gap-4">
          <Field label="Data-base" htmlFor="editar-data-base" required>
            <Input id="editar-data-base" name="data_base" type="date" required defaultValue={dataBase?.slice(0, 10) ?? ""} />
          </Field>
          <Field label="Responsável" htmlFor="editar-responsavel" optional>
            <Input id="editar-responsavel" name="responsavel" maxLength={200} defaultValue={responsavel} />
          </Field>
          {estado.erro && <Retorno estado={estado} />}
        </form>
      </Dialog>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Item: incluir à mão
// ---------------------------------------------------------------------------
function CamposDoItem({ prefixo, item }: { prefixo: string; item?: ItemDePesquisa }) {
  return (
    <>
      <Field label="Descrição" htmlFor={`${prefixo}-descricao`} required className="md:col-span-4">
        <Textarea
          id={`${prefixo}-descricao`}
          name="descricao"
          rows={2}
          maxLength={2000}
          defaultValue={item?.descricao}
          placeholder="Ex.: Caneta esferográfica azul, ponta média 1,0 mm"
        />
      </Field>
      <Field label="Unidade" htmlFor={`${prefixo}-unidade`} required help="Ex.: UN, CX, RESMA, KG">
        <Input id={`${prefixo}-unidade`} name="unidade" maxLength={40} defaultValue={item?.unidade} />
      </Field>
      <Field label="Quantidade" htmlFor={`${prefixo}-quantidade`} required>
        <Input
          id={`${prefixo}-quantidade`}
          name="quantidade"
          inputMode="decimal"
          maxLength={30}
          defaultValue={item?.quantidade?.exibicao}
        />
      </Field>
      <Field label="Código" htmlFor={`${prefixo}-codigo`} optional help="CATMAT ou CATSER">
        <Input id={`${prefixo}-codigo`} name="codigo" maxLength={40} defaultValue={item?.codigo ?? ""} />
      </Field>
    </>
  );
}

export function NovoItem({ pesquisa }: { pesquisa: string }) {
  // Uma chave por item a incluir (QA-12): repetir depois de a resposta se
  // perder manda a MESMA chave, e a API devolve o item que já gravou. Só um
  // item incluído com sucesso troca a chave para o próximo.
  const [chave, setChave] = useState(() => crypto.randomUUID());
  const { estado, enviando, props } = useFormularioSeguro<EstadoDaGestao>(
    async (anterior, form) => {
      const resultado = await incluirItem(pesquisa, anterior, form);
      if (resultado.ok) setChave(crypto.randomUUID());
      return resultado;
    },
    INICIAL,
    // Incluído: campos limpos para o próximo. Recusado: tudo continua lá.
    (e) => Boolean(e.ok),
  );
  return (
    <form {...props} className="grid gap-4 md:grid-cols-4" data-testid="novo-item">
      <input type="hidden" name="idempotencia" value={chave} />
      <CamposDoItem prefixo="novo" />
      <div className="grid gap-3 md:col-span-4">
        <Retorno
          estado={estado}
          conferir="Se o item já tiver sido gravado, repetir não cria outro igual."
        />
        <Button type="submit" variant="secondary" icon="plus" loading={enviando} className="justify-self-start">
          Incluir item
        </Button>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Item: editar e retirar
// ---------------------------------------------------------------------------
export function EdicaoDoItem({
  pesquisa,
  item,
  emCotacao = false,
}: {
  pesquisa: string;
  item: ItemDePesquisa;
  /**
   * Já há referências coletadas (pacote de 14/11/2026, UX-05/UX-09): a
   * descrição fica só no cabeçalho, unidade e quantidade em leitura, com o
   * motivo — mudar invalidaria a cesta. Retirar o item continua possível.
   */
  emCotacao?: boolean;
}) {
  const { estado, enviando, props } = useFormularioSeguro<EstadoDaGestao>(editarItem.bind(null, pesquisa, item.id, item.revisao), INICIAL);
  const [retirar, setRetirar] = useState(false);
  const [motivo, setMotivo] = useState("");
  const ato = useAto();
  const botaoRetirar = (
    <Button type="button" variant="danger-subtle" icon="trash" onClick={() => setRetirar(true)}>
      Retirar item
    </Button>
  );
  return (
    <Card
      title={emCotacao ? "Item em cotação" : "Dados do item"}
      subtitle={
        emCotacao
          ? undefined
          : "Mudar a descrição ou a unidade devolve o item à coleta: a cesta valia para o item antigo. Mudar só a quantidade refaz o total."
      }
      divided
    >
      {emCotacao ? (
        <div className="grid gap-3" data-testid="item-travado">
          <p className="flex flex-wrap items-center gap-2 text-[length:var(--gc-fs-sm)]">
            <Icon name="lock-simple" />
            <span>
              Unidade <b>{item.unidade}</b> · quantidade <b>{item.quantidade?.exibicao ?? "—"}</b>
            </span>
          </p>
          <p className="text-[length:var(--gc-fs-sm)] text-secundario">
            Travadas durante a cotação: mudar a unidade ou a descrição invalidaria a cesta formada para este item. Para
            alterar, atualize a planilha da pesquisa; com a cotação já concluída, use Nova revisão.
          </p>
          <Retorno estado={ato.estado} />
          <div className="flex flex-wrap gap-2">{botaoRetirar}</div>
        </div>
      ) : (
      <form {...props} className="grid gap-4 md:grid-cols-4" data-testid="edicao-item">
        <CamposDoItem prefixo="item" item={item} />
        <div className="grid gap-3 md:col-span-4">
          <Retorno estado={estado} />
          <Retorno estado={ato.estado} />
          <div className="flex flex-wrap gap-2">
            <Button type="submit" loading={enviando}>
              Salvar item
            </Button>
            {botaoRetirar}
          </div>
        </div>
      </form>
      )}
      <Dialog
        open={retirar}
        onClose={() => setRetirar(false)}
        tone="danger"
        icon="trash"
        title="Retirar o item da pesquisa"
        description="O item sai da cotação e do cálculo, mas não é apagado: ele e os preços dele continuam na trilha."
        footer={
          <>
            <Button variant="ghost" onClick={() => setRetirar(false)}>
              Cancelar
            </Button>
            <Button
              variant="danger"
              loading={ato.ocupado}
              onClick={() => {
                setRetirar(false);
                ato.rodar(() => retirarItem(pesquisa, item.id, motivo));
              }}
            >
              Retirar
            </Button>
          </>
        }
      >
        <Field label="Motivo" htmlFor="retirar-motivo" optional help="A auditoria já registra quem e quando.">
          <Textarea id="retirar-motivo" rows={2} maxLength={1000} value={motivo} onChange={(e) => setMotivo(e.target.value)} />
        </Field>
      </Dialog>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Cesta: desfazer a própria retirada e manter o preço atípico
// ---------------------------------------------------------------------------
export function DesfazerRetirada(props: { pesquisa: string; item: string; referencia: string; revisao: number }) {
  const ato = useAto();
  return (
    <div className="grid gap-2">
      <Alert
        variant="success"
        compact
        actions={
          <Button
            variant="ghost"
            size="sm"
            loading={ato.ocupado}
            onClick={() => ato.rodar(() => desfazerRetirada(props.pesquisa, props.item, props.referencia, props.revisao))}
          >
            Desfazer
          </Button>
        }
      >
        Preço retirado da cesta. Estimativa recalculada.
      </Alert>
      <Retorno estado={ato.estado} />
    </div>
  );
}

export function AlertaDoPreco({
  pesquisa,
  item,
  revisao,
  alerta,
  editavel,
}: {
  pesquisa: string;
  item: string;
  revisao: number;
  alerta: AlertaDePreco;
  editavel: boolean;
}) {
  const ato = useAto();
  if (alerta.mantida) {
    return (
      <Alert variant="info" compact>
        Mantido no cálculo por sua decisão. O alerta acompanha o preço até a emissão.
      </Alert>
    );
  }
  return (
    <div className="grid gap-2" data-testid="alerta-preco">
      <Alert
        variant="warning"
        compact
        title="Confira este preço"
        actions={
          editavel ? (
            <Button
              variant="secondary"
              size="sm"
              loading={ato.ocupado}
              onClick={() => ato.rodar(() => manterPreco(pesquisa, item, alerta.referencia_id, revisao))}
            >
              Manter preço
            </Button>
          ) : undefined
        }
      >
        {alerta.faixa_min && alerta.faixa_max
          ? `Os demais preços usados estão entre ${alerta.faixa_min.exibicao} e ${alerta.faixa_max.exibicao}. Pode haver diferença de especificação, embalagem ou condição de fornecimento.`
          : "Este preço destoa da régua da emissão. Confira a especificação e a origem."}{" "}
        Para tirá-lo do cálculo, use “Retirar da cesta”.
      </Alert>
      <Retorno estado={ato.estado} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// M10b: concluir a cotação e criar revisão
// ---------------------------------------------------------------------------
export function FechamentoDaPesquisa({
  pesquisa,
  estado,
  itens,
  faltam,
  aptas = 0,
}: {
  pesquisa: string;
  estado: string;
  itens: number;
  /** Itens ainda não concluídos: com algum, o botão diz por que não. */
  faltam: number;
  /** Propostas aptas pelo perfil: o mesmo clique as aceita, uma a uma, na trilha. */
  aptas?: number;
}) {
  // Pacote de 14/11/2026 (UX-02): "Concluir cotação" no RODAPÉ da pesquisa;
  // a "Nova revisão" foi para o cabeçalho (`NovaRevisao`).
  const ato = useAto();
  const podeConcluir = itens > 0 && !["completed", "applied", "archived"].includes(estado);
  if (!podeConcluir) return null;
  return (
    <div className="grid gap-2" data-testid="fechamento-pesquisa">
      <div className="flex flex-wrap items-center gap-3">
        <Button
          icon="check-circle"
          disabled={faltam > 0}
          loading={ato.ocupado}
          onClick={() => ato.rodar(() => concluirPesquisa(pesquisa))}
        >
          Concluir cotação
        </Button>
        <span className="text-[length:var(--gc-fs-sm)] text-secundario">
          Os relatórios ficam disponíveis depois de concluir.
        </span>
      </div>
      {aptas > 0 && (
        <p className="text-[length:var(--gc-fs-sm)] text-secundario" data-testid="aptas">
          {faltam > 0
            ? `${aptas} proposta(s) apta(s) serão aceitas ao concluir, quando os demais itens estiverem resolvidos.`
            : `Concluir aceita ${aptas} proposta(s) apta(s) pelo perfil do órgão — preço, CV e mínimo de referências conferidos.`}
        </p>
      )}
      {faltam > 0 && (
        <p className="text-[length:var(--gc-fs-sm)] text-secundario">
          Para concluir, todos os itens precisam estar concluídos. Faltam {faltam}.
        </p>
      )}
      <Retorno estado={ato.estado} />
    </div>
  );
}

/**
 * Nova revisão (pacote de 14/11/2026, UX-02): no cabeçalho, só para a
 * cotação concluída ou aplicada — a versão atual fica guardada como está.
 */
export function NovaRevisao({ pesquisa }: { pesquisa: string }) {
  const [revisar, setRevisar] = useState(false);
  const [motivo, setMotivo] = useState("");
  const ato = useAto();
  return (
    <div className="grid gap-2">
      <Button variant="secondary" icon="arrows-clockwise" onClick={() => setRevisar(true)}>
        Nova revisão
      </Button>
      <Retorno estado={ato.estado} />
      <Dialog
        open={revisar}
        onClose={() => setRevisar(false)}
        icon="arrows-clockwise"
        title="Criar uma revisão"
        description="A revisão é a mesma pesquisa numa versão nova e editável, com os itens e os preços copiados. A versão atual fica guardada como está."
        footer={
          <>
            <Button variant="ghost" onClick={() => setRevisar(false)}>
              Cancelar
            </Button>
            <Button
              loading={ato.ocupado}
              onClick={() => {
                setRevisar(false);
                ato.rodar(() => criarRevisao(pesquisa, motivo));
              }}
            >
              Criar revisão
            </Button>
          </>
        }
      >
        <Field label="Motivo da revisão" htmlFor="revisao-motivo" optional>
          <Textarea id="revisao-motivo" rows={2} maxLength={1000} value={motivo} onChange={(e) => setMotivo(e.target.value)} />
        </Field>
      </Dialog>
    </div>
  );
}
// ---------------------------------------------------------------------------
// M10b: pesquisar preços de UM item (pelo worker)
// ---------------------------------------------------------------------------
export function BuscaDoItem({
  pesquisa,
  item,
  termo,
  uf,
  chave,
}: {
  pesquisa: string;
  item: string;
  termo: string;
  uf: string;
  chave: string;
}) {
  const { estado, enviando, props } = useFormularioSeguro<EstadoDaGestao>(buscarItem.bind(null, pesquisa, item, chave), INICIAL);
  return (
    <Card
      title="Pesquisar preços deste item"
      subtitle="A descrição do item continua sendo a referência de comparação; o termo só amplia a consulta às fontes oficiais."
      divided
    >
      {/* A largura que decide é a do CARTÃO, não a da janela: na coluna do
          meio, entre Itens e Cesta, o cartão é estreito mesmo em 1366 px.
          Termo, período e UF numa linha quando cabem; senão o termo ganha a
          linha e período e UF vão para a de baixo; no estreito, um por linha.
          `items-end` alinha os controles pela base mesmo se um rótulo quebrar. */}
      <form {...props} className="@container grid gap-4" data-testid="busca-item">
        <div
          className="grid items-end gap-4 @sm:grid-cols-[minmax(calc(var(--space-16)*3),1fr)_calc(var(--space-16)*1.75)] @2xl:grid-cols-[minmax(0,1fr)_calc(var(--space-16)*3)_calc(var(--space-16)*1.75)]"
          data-testid="busca-campos"
        >
          <Field label="Termo da busca" htmlFor="busca-termo" className="@sm:col-span-2 @2xl:col-span-1">
            <Input id="busca-termo" name="termo" defaultValue={termo} maxLength={300} />
          </Field>
          <Field label="Período das compras" htmlFor="busca-janela">
            <Select
              id="busca-janela"
              name="janela"
              options={JANELAS_DA_BUSCA}
              defaultValue={String(JANELA_PADRAO_DIAS)}
            />
          </Field>
          <Field label="UF" htmlFor="busca-uf" optional>
            <Input id="busca-uf" name="uf" maxLength={2} defaultValue={uf} />
          </Field>
        </div>
        <div className="grid gap-3">
          <Retorno estado={estado} />
          <div className="flex flex-wrap gap-2">
            <Button type="submit" name="modo" value="manual" variant="secondary" icon="magnifying-glass" loading={enviando}>
              Pesquisar preços
            </Button>
            <Button type="submit" name="modo" value="automatico" loading={enviando}>
              Cotação automática deste item
            </Button>
          </div>
          <p className="text-[length:var(--gc-fs-sm)] text-secundario">
            Pesquisar preços busca pela descrição e pelo seu termo, em todas as fontes oficiais. A cotação automática amplia sozinha com sinônimos e variantes de unidade; cada candidato recebe o rótulo de equivalência antes de qualquer preço entrar na cesta.
          </p>
        </div>
      </form>
    </Card>
  );
}

export function ProgressoDaBusca({ jobId }: { jobId: string }) {
  const router = useRouter();
  const { job, erro } = useJob(jobId, () => router.refresh());
  if (!job) return <Alert variant="info" compact>{erro ?? "Consultando a busca..."}</Alert>;
  if (job.estado === "succeeded")
    return (
      <Alert variant="success" compact title="Busca concluída">
        {job.resultado?.mensagem || "As referências encontradas estão abaixo."}
      </Alert>
    );
  if (job.estado === "failed")
    return (
      <Alert variant="error" compact>
        A busca não terminou. O que já estava no item continua; tente de novo.
      </Alert>
    );
  return <Alert variant="info" compact>{job.estado === "queued" ? "Busca na fila." : "Consultando as fontes oficiais..."}</Alert>;
}
