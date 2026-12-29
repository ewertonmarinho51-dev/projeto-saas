"use client";

import { useEffect, useState, useTransition, type FormEvent } from "react";

import { abrirConvite, enviarResposta, type ConviteAberto, type Recibo } from "@/app/cotar/acoes";
import { dataCurta } from "@/components/precos";
import { Alert, Button, Card, Field, Input, PageHead, Spinner } from "@/design-system";

/** Pedido, preços e recibo. O segredo vem do fragmento do endereço. */
export function RespostaDoFornecedor() {
  const [segredo, setSegredo] = useState("");
  const [convite, setConvite] = useState<ConviteAberto | null>(null);
  const [recibo, setRecibo] = useState<Recibo | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  // Uma por abertura: reenviar o mesmo formulário devolve o mesmo recibo.
  const [chave, setChave] = useState("");
  const [enviando, iniciar] = useTransition();

  useEffect(() => {
    let vivo = true;
    const doEndereco = window.location.hash.slice(1);
    void abrirConvite(doEndereco)
      .catch(() => ({ dados: null, erro: "Não foi possível abrir agora. Recarregue a página." }))
      .then(({ dados, erro: falha }) => {
        if (!vivo) return;
        setSegredo(doEndereco);
        setChave(crypto.randomUUID());
        setConvite(dados);
        setErro(falha);
      });
    return () => {
      vivo = false;
    };
  }, []);

  // `onSubmit`, e não `action`: o React limpa o formulário depois da action,
  // e um erro apagaria todos os preços digitados.
  function enviar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    const form = new FormData(evento.currentTarget);
    setErro(null);
    iniciar(async () => {
      try {
        const { dados, erro: falha } = await enviarResposta(form);
        if (dados) setRecibo(dados);
        setErro(falha);
      } catch {
        setErro("A conexão caiu. Os preços continuam aqui: envie de novo.");
      }
    });
  }

  const protocolo = recibo ?? (convite?.estado === "respondido" ? convite : null);
  if (protocolo) {
    return (
      <Alert variant="success" title={recibo?.estado === "recebido" ? "Cotação recebida" : "Este convite já foi respondido"}>
        Protocolo <strong className="gc-mono" data-testid="protocolo">{protocolo.protocolo}</strong>, em{" "}
        {dataCurta(protocolo.recebida_em)}. Guarde este número. Para corrigir, peça um novo convite ao órgão.
      </Alert>
    );
  }
  if (!convite) {
    return erro ? <Alert variant="error" title={erro} /> : <Spinner label="Abrindo o convite" />;
  }
  return (
    <>
      <PageHead
        title="Responder cotação"
        desc={`${convite.orgao} pede os preços de ${convite.fornecedor}. ${convite.solicitacao}. Responda até ${dataCurta(convite.expira_em)}.`}
      />
      <form onSubmit={enviar} className="grid gap-6">
        <input type="hidden" name="segredo" value={segredo} />
        <input type="hidden" name="chave" value={chave} />
        <Card title="Preços" subtitle="Preço de uma unidade, com impostos e frete. Deixe em branco o que não fornece." divided>
          <ul className="grid gap-6">
            {convite.itens.map((i) => (
              <li key={i.id} className="grid gap-3 border-b border-linha pb-5 last:border-0 last:pb-0" data-testid="item-do-convite">
                <input type="hidden" name="item" value={i.id} />
                <input type="hidden" name={`unidade_${i.id}`} value={i.unidade} />
                <p className="wrap-anywhere">
                  <span className="gc-mono text-secundario">{i.numero}</span> {i.descricao}
                </p>
                <div className="grid gap-4 sm:grid-cols-3">
                  <Field
                    label={`Preço por ${i.unidade}`}
                    htmlFor={`valor_${i.id}`}
                    help={i.quantidade ? `Quantidade: ${i.quantidade.replace(/\.?0+$/, "").replace(".", ",")}` : undefined}
                  >
                    <Input id={`valor_${i.id}`} name={`valor_${i.id}`} inputMode="decimal" maxLength={30} placeholder="Ex.: 12,34" autoComplete="off" />
                  </Field>
                  <Field label="Marca" htmlFor={`marca_${i.id}`} optional>
                    <Input id={`marca_${i.id}`} name={`marca_${i.id}`} maxLength={120} autoComplete="off" />
                  </Field>
                  <Field label="Observação" htmlFor={`observacao_${i.id}`} optional>
                    <Input id={`observacao_${i.id}`} name={`observacao_${i.id}`} maxLength={1000} autoComplete="off" />
                  </Field>
                </div>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Quem responde" divided>
          <div className="grid gap-5 sm:grid-cols-2">
            <Field label="CNPJ da empresa" htmlFor="cnpj" required help="O mesmo para o qual o convite foi enviado.">
              <Input id="cnpj" name="cnpj" required maxLength={20} inputMode="numeric" autoComplete="off" />
            </Field>
            <Field label="Seu nome" htmlFor="respondente" required>
              <Input id="respondente" name="respondente" required minLength={3} maxLength={200} autoComplete="name" />
            </Field>
            <Field label="Proposta válida até" htmlFor="valida_ate" required>
              <Input id="valida_ate" name="valida_ate" type="date" required />
            </Field>
            <Field label="Proposta assinada" htmlFor="anexo" optional help="PDF, PNG ou JPEG de até 5 MB.">
              <Input id="anexo" name="anexo" type="file" accept=".pdf,.png,.jpg,.jpeg" />
            </Field>
          </div>
        </Card>
        <div aria-live="assertive">{erro && <Alert variant="error" title={erro} />}</div>
        <div>
          <Button type="submit" size="lg" loading={enviando}>
            {enviando ? "Enviando" : "Enviar cotação"}
          </Button>
        </div>
      </form>
    </>
  );
}
