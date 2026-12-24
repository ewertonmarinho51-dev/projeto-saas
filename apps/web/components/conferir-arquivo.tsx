"use client";

import { useRef, useState } from "react";

import { hashLegivel, LIMITE_DO_ARQUIVO, sha256Hex, tamanhoLegivel } from "@/components/verificacao";
import { Alert, FileUpload } from "@/design-system";

type Resultado = { nome: string; tamanho: number; hash: string; confere: boolean };

/**
 * Conferência de integridade: o SHA-256 do arquivo é calculado NESTE
 * aparelho e comparado com o registrado. O arquivo não é enviado.
 */
export function ConferirArquivo({ esperado, formato }: { esperado: string; formato: string }) {
  const [resultado, setResultado] = useState<Resultado | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [calculando, setCalculando] = useState(false);
  // Trocar de arquivo no meio do cálculo: só o último escolhido responde.
  const pedido = useRef(0);

  async function conferir(arquivos: File[]) {
    const arquivo = arquivos[0];
    if (!arquivo) return;
    const meu = ++pedido.current;
    setResultado(null);
    setErro(null);
    if (arquivo.size > LIMITE_DO_ARQUIVO) {
      setErro("O arquivo passa de 50 MB, o maior tamanho que o Gov Conect emite: não é o documento registrado.");
      return;
    }
    setCalculando(true);
    try {
      const hash = await sha256Hex(await arquivo.arrayBuffer());
      if (meu === pedido.current) {
        setResultado({ nome: arquivo.name, tamanho: arquivo.size, hash, confere: hash === esperado });
      }
    } catch {
      if (meu === pedido.current) setErro("Este navegador não conseguiu ler o arquivo. Tente de novo ou use outro navegador.");
    } finally {
      if (meu === pedido.current) setCalculando(false);
    }
  }

  return (
    <div className="grid gap-4">
      <FileUpload
        title="Arraste o arquivo aqui ou"
        action="selecione no aparelho"
        hint={`O arquivo ${formato.toUpperCase()} que você recebeu. Ele não é enviado: a conferência é feita neste aparelho.`}
        inputLabel="Arquivo a conferir"
        multiple={false}
        files={resultado ? [{ name: resultado.nome, meta: tamanhoLegivel(resultado.tamanho) }] : []}
        onFiles={conferir}
      />
      <div aria-live="polite" className="grid gap-4" data-testid="conferencia">
        {calculando && <p role="status">Calculando...</p>}
        {erro && <Alert variant="error">{erro}</Alert>}
        {resultado?.confere && (
          <Alert variant="success" title="O arquivo é idêntico ao emitido">
            Nenhum byte mudou desde a emissão. SHA-256 <span className="gc-mono break-words">{hashLegivel(resultado.hash)}</span>
          </Alert>
        )}
        {resultado && !resultado.confere && (
          <Alert variant="error" title="O arquivo não corresponde a este código">
            <p>
              O conteúdo é diferente do registrado. Isso acontece quando o documento foi alterado, quando foi aberto e salvo
              de novo (no Word ou no Excel) ou quando é outro formato do mesmo relatório: cada arquivo tem o próprio código.
            </p>
            <p>
              SHA-256 deste arquivo: <span className="gc-mono break-words">{hashLegivel(resultado.hash)}</span>
            </p>
          </Alert>
        )}
      </div>
    </div>
  );
}
