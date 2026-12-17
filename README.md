# DDC Sprint Report Agent

Agente serverless em **Python 3.11+** hospedado na **Vercel** para automatizar a geração dos relatórios executivos em inglês do projeto **DDC (Drilling and Completion / Digital Twin)** a partir dos eventos oficiais de sprint do **Jira**:

1. **Sprint Planning Report** (`POST /api/webhook/sprint-started`) — disparado quando a sprint é iniciada no Jira. Captura o snapshot inicial (baseline) no **Vercel Blob**, audita campos obrigatórios das issues, gera o rascunho em inglês via Gemini (em tempo futuro/planejado) e envia alertas + rascunho ao Slack das lideranças.
2. **Sprint Review Report** (`POST /api/webhook/sprint-completed`) — disparado quando a sprint é encerrada no Jira. Confronta o estado final contra o snapshot inicial, calcula deterministicamente `Added`, `Removed` (incluindo issues abortadas/canceladas), `Carried Over` e métricas de **Story Points**, pagina comentários/changelogs truncados, gera o relatório executivo multi-disciplinar em inglês e envia métricas de aderência + rascunho ao Slack.

> **Arquitetura desacoplada:** este serviço é **100% independente** do NotebookLM (`Gestão do Backlog CNOOC - V2`) e do Téo Integrator. Ele comunica-se diretamente com a API REST/Agile do Jira, a API do Google Gemini (`google-genai`), o **Vercel Blob** (SDK oficial Python) e o **Slack**.
>
> **Human-in-the-loop:** nenhum relatório é enviado diretamente ao cliente. Os rascunhos chegam no canal interno das lideranças (**Engenharia de Software, Ciência de Dados, QA, UX/UI Design** e **Gerente de Projeto**) para revisão final.

---

## Estrutura do Projeto

```text
ddc-sprint-report-agent/
├── api/
│   ├── index.py                       # Entrypoint unificado da Vercel (roteia /health, /api/health e webhooks)
│   ├── health.py                      # GET /api/health (também acessível em /health e /)
│   └── webhook/
│       ├── sprint_started.py          # POST /api/webhook/sprint-started
│       └── sprint_completed.py        # POST /api/webhook/sprint-completed
├── src/
│   ├── config.py                      # Leitura centralizada de variáveis de ambiente (token/session Jira + Blob prefixado)
│   ├── jira_client.py                 # API Jira Agile/REST (27 campos + expand=changelog + ADF -> texto + paginação)
│   ├── storage.py                     # Persistência de snapshot (SDK oficial vercel.blob.sync Private/Public + fallback /tmp)
│   ├── scope_diff.py                  # Cálculo determinístico de Added / Removed (incl. Cancelled/Aborted) / Carried Over + Story Points
│   ├── auditor.py                     # Auditoria prévia (campos vazios) + validador anti-alucinação (collect_valid_keys)
│   ├── generator.py                   # Integração google-genai (Gemini, temperature=0.15, compactação JSON)
│   └── notifier.py                    # Envio formatado para Slack Incoming Webhook (com chunking seguro)
├── prompts/
│   ├── planning_report.md             # Template oficial do Sprint Planning Report
│   └── review_report.md               # Template oficial do Sprint Review Report
├── tests/
│   ├── test_scope_diff.py             # Testes de baseline, modo degradado, Story Points e canceladas/abortadas
│   ├── test_auditor.py                # Testes de auditoria prévia, regex e collect_valid_keys
│   └── test_jira_client.py            # Testes de auth token/session, parser ADF e todos os campos ricos do Jira
├── .env.example
├── .gitignore
├── pyproject.toml                     # Dependências (uv na Vercel) + [tool.vercel] entrypoint = "api.index:handler"
├── pytest.ini                         # Configuração do pytest (pythonpath = .)
├── requirements.txt                   # Dependências para ambientes locais/venv
├── vercel.json                        # Configuração de maxDuration (60s) para api/index.py
└── README.md
```

---

## Campos Coletados do Jira

Na consulta principal (`GET /rest/agile/1.0/sprint/{sprint_id}/issue` com `expand=changelog` e paginação completa de 100 em 100), o agente coleta **27 campos** + histórico de transições:

- **Identificação e classificação:** `key`, `summary`, `description` (ADF → texto simples), `issuetype`, `status` (`name` + `statusCategory`), `priority`, `labels`, `components`, `fixVersions`.
- **Pessoas e datas:** `assignee`, `reporter`, `created`, `updated`, `resolutiondate`.
- **Hierarquia e dependências:** `parent` (com fallback automático para `customfield_10014` / Epic Link) e `issuelinks` (`Blocks`, `Is blocked by`, `Relates to`, etc.).
- **Sprints e Story Points:**
  - `sprints`: lido de `customfield_10020`, `10010`, `10007` ou `10005` (suporta tanto objetos Cloud quanto strings GreenHopper do Jira Server).
  - `story_points`: detecta automaticamente o primeiro valor numérico não-nulo entre `JIRA_STORY_POINTS_FIELD` (se configurada) e `customfield_10016`, `10002`, `10004`, `10008`, `10026`.
- **Comentários e Changelog:** `comment` e `changelog` são lidos inline na busca em lote; para issues de `Added`, `Removed` e `Carried Over`, caso algum histórico venha truncado (`total > len`), o cliente pagina automaticamente via `GET /rest/api/3/issue/{key}/comment` e `GET /rest/api/3/issue/{key}/changelog`.

---

## Variáveis de Ambiente

Copie `.env.example` para `.env` e preencha os valores:

| Variável | Obrigatória | Descrição |
| --- | :---: | --- |
| `JIRA_BASE_URL` | Sim | URL base do Jira Cloud (ex.: `https://jiracesar.atlassian.net`) |
| `JIRA_AUTH_STRATEGY` | Não | Estratégia de autenticação no Jira: `"token"` (padrão recomendado) ou `"session"` (bypass SSO) |
| `JIRA_USER_EMAIL` | Se `token` | E-mail da conta no Jira Cloud (usado com `JIRA_AUTH_STRATEGY="token"`) |
| `JIRA_API_TOKEN` | Se `token` | API Token gerado em [Atlassian Account Security](https://id.atlassian.com/manage-profile/security/api-tokens) |
| `JIRA_SESSION_TOKEN` | Se `session` | Token de sessão do navegador (`cloud.session.token`) para `JIRA_AUTH_STRATEGY="session"` (bypass SSO) |
| `JIRA_XSRF_TOKEN` | Opcional (`session`) | Token XSRF (`atlassian.xsrf.token`) para `JIRA_AUTH_STRATEGY="session"` |
| `JIRA_PROJECT_KEY` | Não | Chave padrão do projeto (padrão: `DDC`) |
| `JIRA_STORY_POINTS_FIELD` | Não | ID do customfield de Story Points (se vazio, detecta automaticamente entre `customfield_10016`, `10002`, `10004`, `10008`, `10026`) |
| `GEMINI_API_KEY` | Sim | Chave da API do Google Gemini |
| `GEMINI_MODEL` | Não | Modelo Gemini utilizado (padrão: `gemini-3.5-flash-lite`) |
| `SLACK_WEBHOOK_URL` | Recomendada | Incoming Webhook do canal das lideranças no Slack (se vazia ou indisponível, o relatório ainda retorna em `report_markdown` com HTTP `200`) |
| `WEBHOOK_SECRET` | Sim | Segredo compartilhado enviado pelo Jira Automation no header `X-Webhook-Secret` |
| `BLOB_READ_WRITE_TOKEN` *(ou `DDC_READ_WRITE_TOKEN`)* | Produção | Token do Vercel Blob (Private ou Public) para persistir snapshots. O sistema reconhece automaticamente `BLOB_READ_WRITE_TOKEN`, `{JIRA_PROJECT_KEY}_READ_WRITE_TOKEN` (ex.: `DDC_READ_WRITE_TOKEN`) ou qualquer `*_READ_WRITE_TOKEN`. Se ausente, usa fallback local em `/tmp/ddc_sprint_snapshots` |

---

## Como Testar Localmente

### 1. Preparar ambiente virtual e rodar os testes unitários

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

pytest -v
```

### 2. Subir os endpoints localmente com Vercel CLI

```bash
npm i -g vercel
cp .env.example .env
# Edite o .env com suas credenciais locais (BLOB_READ_WRITE_TOKEN pode ficar vazio para usar /tmp)

vercel dev
```

O servidor ficará disponível em `http://localhost:3000`.

### 3. Testar o endpoint de saúde (`GET /api/health` ou `/health`)

```bash
curl -s http://localhost:3000/api/health | python3 -m json.tool
```

### 4. Testar os webhooks sem criar/iniciar/encerrar sprint no Jira

O agente realiza **apenas leitura (`GET`)** no Jira — nunca altera sprints nem issues. Portanto, você pode testar em desenvolvimento (`http://localhost:3000`) ou diretamente em produção (`https://<seu-projeto>.vercel.app`) usando o `sprint_id` de qualquer sprint real já existente do projeto DDC:

#### Fluxo A (`POST /api/webhook/sprint-started`)

```bash
curl -s -X POST https://<seu-projeto>.vercel.app/api/webhook/sprint-started \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: <SEU_WEBHOOK_SECRET>" \
  -d '{
    "sprint_id": "19791",
    "sprint_name": "DDC Test Sprint 19791",
    "start_date": "2026-05-25T09:00:00.000Z",
    "end_date": "2026-06-05T18:00:00.000Z",
    "goal": "Deliver core infrastructure foundation and analytical reporting MVP.",
    "project_key": "DDC"
  }' | python3 -m json.tool
```

Esse chamado salva o baseline em `snapshots/DDC_sprint_19791_start.json` no **Vercel Blob** (ou em `/tmp/ddc_sprint_snapshots/` localmente), executa a auditoria prévia, gera o Planning Report e envia ao Slack.

#### Fluxo B (`POST /api/webhook/sprint-completed`)

```bash
curl -s -X POST https://<seu-projeto>.vercel.app/api/webhook/sprint-completed \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: <SEU_WEBHOOK_SECRET>" \
  -d '{
    "sprint_id": "19791",
    "sprint_name": "DDC Test Sprint 19791",
    "start_date": "2026-05-25T09:00:00.000Z",
    "end_date": "2026-06-05T18:00:00.000Z",
    "goal": "Deliver core infrastructure foundation and analytical reporting MVP.",
    "project_key": "DDC"
  }' | python3 -m json.tool
```

> **Modo degradado seguro:** se `sprint-completed` for disparado para uma sprint cujo snapshot inicial não exista (ex.: sprint iniciada antes do deploy), o serviço registra um aviso nos logs e no Slack informando que `Added` e `Removed` de baseline não puderam ser comparados, mantendo o cálculo de `Carried Over` e de issues canceladas/abortadas pelo estado final.

---

## Versionamento no GitHub e Deploy na Vercel

### 1. Subir para o GitHub

```bash
git init -b main
git add .
git commit -m "feat: initial DDC Sprint Report Agent for Vercel Serverless"
git remote add origin https://github.com/<seu-usuario>/ddc-sprint-report-agent.git
git push -u origin main
```

### 2. Importar e configurar na Vercel

1. Acesse [vercel.com/new](https://vercel.com/new) e importe o repositório `ddc-sprint-report-agent`.
   - A Vercel CLI 69+ lê automaticamente `pyproject.toml` (`[project] dependencies` via `uv` e `[tool.vercel] entrypoint = "api.index:handler"`).
2. Em **Settings → Environment Variables**, cadastre:
   - `JIRA_BASE_URL`
   - `JIRA_AUTH_STRATEGY` (`token` ou `session`)
   - Para `token`: `JIRA_USER_EMAIL` e `JIRA_API_TOKEN`
   - Para `session` (bypass SSO): `JIRA_SESSION_TOKEN` e `JIRA_XSRF_TOKEN`
   - `JIRA_PROJECT_KEY` (`DDC`)
   - `GEMINI_API_KEY`
   - `GEMINI_MODEL` (`gemini-3.5-flash-lite`)
   - `SLACK_WEBHOOK_URL`
   - `WEBHOOK_SECRET` (gere um segredo forte com `openssl rand -hex 32`)
3. Em **Storage → Create Database → Blob**, crie um **Vercel Blob Store** (Private recomendado) e conecte-o ao projeto.
   - Se conectar com o prefixo padrão, a Vercel injeta `BLOB_READ_WRITE_TOKEN`; se usar o prefixo `DDC`, injeta `DDC_READ_WRITE_TOKEN` — ambos são detectados automaticamente.
4. Faça o **Redeploy** e valide o endpoint de saúde:
   ```bash
   curl -s https://<seu-projeto>.vercel.app/api/health
   ```
   Verifique se `jira`, `gemini`, `slack`, `webhook_secret` e `storage.vercel_blob_configured` retornam `true` (com `storage.mode: "vercel_blob"`).

---

## Configuração das Regras no Jira Automation

No projeto **DDC** no Jira Cloud, acesse **Project Settings → Automation → Create rule**. Crie duas regras separadas:

### Regra 1: Gerar Sprint Planning Report (`Sprint started`)

1. **Trigger (Gatilho):** selecione **Sprint started** e escolha o board oficial do projeto DDC.
2. **Action (Ação):** selecione **Send web request**:
   - **Web request URL:**
     ```text
     https://<seu-projeto>.vercel.app/api/webhook/sprint-started
     ```
   - **HTTP method:** `POST`
   - **Web request body:** `Custom data`
   - **Headers:**
     - `Content-Type`: `application/json`
     - `X-Webhook-Secret`: `<mesmo valor configurado em WEBHOOK_SECRET na Vercel>`
   - **Custom data (Payload JSON):**
     ```json
     {
       "sprint_id": "{{sprint.id}}",
       "sprint_name": "{{sprint.name}}",
       "start_date": "{{sprint.startDate}}",
       "end_date": "{{sprint.endDate}}",
       "goal": "{{sprint.goal}}",
       "project_key": "DDC"
     }
     ```
   - Opcional: marque **Delay execution of subsequent rule actions until we've received a response for this web request** para visualizar o retorno HTTP `200` no Audit Log do Jira Automation.
3. Nomeie a regra como **`DDC - Sprint Planning Report Agent`** e clique em **Turn it on**.

### Regra 2: Gerar Sprint Review Report (`Sprint completed`)

1. **Trigger (Gatilho):** selecione **Sprint completed** no mesmo board oficial do projeto DDC.
2. **Action (Ação):** selecione **Send web request**:
   - **Web request URL:**
     ```text
     https://<seu-projeto>.vercel.app/api/webhook/sprint-completed
     ```
   - **HTTP method:** `POST`
   - **Web request body:** `Custom data`
   - **Headers:**
     - `Content-Type`: `application/json`
     - `X-Webhook-Secret`: `<mesmo valor configurado em WEBHOOK_SECRET na Vercel>`
   - **Custom data (Payload JSON):**
     ```json
     {
       "sprint_id": "{{sprint.id}}",
       "sprint_name": "{{sprint.name}}",
       "start_date": "{{sprint.startDate}}",
       "end_date": "{{sprint.endDate}}",
       "goal": "{{sprint.goal}}",
       "project_key": "DDC"
     }
     ```
3. Nomeie a regra como **`DDC - Sprint Review Report Agent`** e clique em **Turn it on**.

---

## Segurança e Confiabilidade

- **Autenticação de Webhook:** comparação em tempo constante (`hmac.compare_digest`) do header `X-Webhook-Secret`.
- **Somente leitura no Jira:** o serviço usa exclusivamente requisições `GET` no Jira, sem risco de alterar sprints ou issues.
- **Auditoria Prévia Determinística:** sinaliza antes da revisão qualquer issue sem responsável (`assignee`), sem épico/feature pai (`parent` ou `customfield_10014`) ou sem descrição.
- **Classificação Precisa de Canceladas/Abortadas:** issues encerradas com status como `Cancelled`, `Aborted`, `Won't Do` ou `Discarded` são separadas de `Delivered` e contabilizadas em `Removed` (tanto em contagem quanto em Story Points).
- **Validação Anti-Alucinação (Regex):** toda chave `DDC-\d+` citada no relatório gerado pela IA é verificada contra `collect_valid_keys` (união de `issue.key`, `parent`, `issuelinks`, `description` e `comments` reais retornados pelo Jira). Qualquer chave inventada dispara um alerta explícito no topo da mensagem do Slack.
- **Baixa Temperatura (`0.15`) e Compactação de Payload:** garante máxima fidelidade factual aos dados do Jira e baixo consumo de tokens por chamada.
