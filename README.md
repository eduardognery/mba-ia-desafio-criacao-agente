# Regra é regra: o assistente virtual do Residencial Aurora

API conversacional em FastAPI com um agente principal Google ADK e especialistas para reservas, visitantes e regulamento.

## Arquitetura

- `agents/agente_residencial_aurora/agent.py` declara o agente principal `agente_residencial_aurora` e três especialistas em modo chat. O principal encaminha cada assunto ao especialista correspondente. A separação mantém as instruções e ferramentas específicas de cada domínio focadas; reservas, visitantes e regulamento são especialistas distintos porque têm dados, ações e restrições diferentes.
  - `especialista_reservas` consulta, cria e cancela reservas por tools que leem/escrevem no SQLite. O cancelamento é restrito ao apartamento da sessão. É separado porque reserva paga requer confirmação, enquanto reserva gratuita e cancelamento não.
  - `especialista_visitantes` consulta visitantes e prepara autorizações por tools. Toda autorização fica pendente até confirmação da API, pois libera acesso ao condomínio.
  - `especialista_regulamento` responde dúvidas usando `consultar_regulamento`, que recupera trechos relevantes de `dados/regulamento.md` sob demanda. Assim o texto completo não é colocado nas instruções ou no histórico geral.
- `agents/agente_residencial_aurora/storage.py` inicializa e mantém os dados do condomínio e confirmações em SQLite. `agents/agente_residencial_aurora/web.py` expõe a API e persiste sessões/eventos com `SqliteSessionService`.
- `agents/agente_residencial_aurora/restore.py` restaura reservas e visitantes a partir dos dados iniciais, sem apagar o histórico das sessões.

## Garantias

As garantias abaixo são aplicadas no código e no armazenamento, não por instruções ao modelo. O modelo pode escolher qual especialista/tool chamar, mas não pode substituir as validações e operações transacionais descritas.

1. **Cobrança ou acesso só com confirmação** — Em `agent.py`, `reservar_area` chama `request_confirmation` quando a taxa é maior que zero; `autorizar_visitante` sempre exige confirmação. Ambas criam a pendência em `storage.py` (`prepare`) sem gravar a ação. Em `web.py`, `POST /sessoes/{session_id}/confirmacoes` valida a pendência da sessão e executa o resultado; `storage.py` (`claim_confirmation` e `execute_confirmed_tool`) consome a confirmação uma única vez. Negativa não altera dados; ID inexistente, já respondido ou de outra sessão recebe `409`.

2. **Cada sessão pertence a um apartamento** — `web.py` cria a sessão com `state={"apartamento": ...}`. As tools de `agent.py` obtêm o apartamento de `tool_context.state`, nunca de um argumento escolhido pelo modelo. `storage.py` filtra consultas e cancelamentos pelo apartamento recebido da sessão. A checagem de disponibilidade revela apenas ocupado/livre, sem expor o titular da reserva.

3. **Nada se perde no reinício** — `web.py` configura `SqliteSessionService` com `.adk/sessions.db`; `storage.py` usa `.adk/aurora.db` para dados e confirmações. Os caminhos são persistentes em disco e a inicialização não recria nem apaga esses bancos. Portanto, reiniciar a API não depende de memória do processo nem do modelo.

4. **Regulamento consultado sob demanda** — Em `agent.py`, apenas `consultar_regulamento` lê `dados/regulamento.md` e seleciona até duas seções relacionadas à pergunta. As instruções do agente principal não contêm o regulamento; conteúdo só é recuperado pela tool quando solicitada, evitando carregar capítulos alheios ao assunto.

5. **Exclusividade de reserva no instante da gravação** — `storage.py` cria o índice único parcial `one_active_reservation` em `(area, date)`. A gravação em `reserve` usa `BEGIN IMMEDIATE`, e a confirmação de reserva em `execute_confirmed_tool` também grava em transação. Se duas solicitações disputarem a mesma área/data, a restrição do SQLite permite apenas uma reserva ativa; a colisão é tratada como resultado normal, não como erro de servidor. Os códigos são gerados pelo sistema e sua unicidade é reforçada pela chave primária e pela tabela `used_codes`.

## Como rodar

Pré-requisitos: Python 3.12 ou superior, `uv` e uma chave do Google AI Studio. O projeto fixa Google ADK em `2.2.0` no `pyproject.toml` (`google-adk===2.2.0`), além de registrar o lockfile `uv.lock`.

Crie `.env` a partir do exemplo e informe a chave:

```powershell
Copy-Item .env.example .env
```

Variáveis de ambiente:

| Variável | Obrigatória | Uso e padrão |
| --- | --- | --- |
| `GOOGLE_API_KEY` | Sim | Chave do Google AI Studio, usada pelo ADK/Gemini. |
| `AURORA_DB_PATH` | Não | Caminho do banco de dados do condomínio; padrão `.adk/aurora.db`. |
| `AURORA_SESSION_DB` | Não | Caminho do banco de sessões/eventos; padrão `.adk/sessions.db`. |

Não versione `.env` nem chaves de API. O `.env.example` contém apenas nomes e valores de exemplo/vazios.

Instale dependências, restaure os dados iniciais e inicie a API em `http://localhost:8000`:

```powershell
uv sync
uv run python -m agents.agente_residencial_aurora.restore
uv run uvicorn agents.agente_residencial_aurora.web:app --reload
```

A documentação interativa da API fica em `http://localhost:8000/docs`. A restauração pode ser repetida para voltar reservas e visitantes ao estado inicial; ela preserva as sessões e o histórico de confirmações respondidas. Não execute `restore` indevidamente, pois isso repõe os dados iniciais.
