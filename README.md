# pncp-norte

Robô que consulta o PNCP (Portal Nacional de Contratações Públicas) todo dia útil às 7h20 (Manaus) e guarda o resultado em `dados/`. Ele busca licitações de impressão, computadores, notebooks e nobreak em AM, AC, RR e RO.

- `dados/ultimo.json`: resultado mais recente.
- `dados/AAAA-MM-DD/resultado.json`: histórico de cada dia.
- `dados/editais/`: texto dos editais e termos de referência.
- `dados/acompanhamento.json`: processos acompanhados.
- `config.json`: estados, modalidades e palavras-chave.

Para rodar na hora: aba **Actions**, depois **Consulta PNCP diária**, depois **Run workflow**.

Os dados vêm de fontes públicas (Lei 14.133/2021, art. 174).
