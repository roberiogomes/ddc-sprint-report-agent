# DDC Sprint Report Agent

Agente serverless em **Python** hospedado na **Vercel** para automatizar a geração dos relatórios executivos em inglês do projeto **DDC (Drilling and Completion / Digital Twin)** a partir dos eventos oficiais de sprint do **Jira**:

1. **Sprint Planning Report** (`POST /api/webhook/sprint-started`) — disparado quando a sprint é iniciada no Jira. Captura o snapshot inicial (baseline), audita campos obrigatórios das issues, gera o rascunho em inglês via Gemini e envia alertas + rascunho ao Slack das lideranças.
2. **Sprint Review Report** (`POST /api/webhook/sprint-completed`) — disparado quando a sprint é encerrada no Jira. Confronta o estado final contra o snapshot inicial, calcula deterministicamente `Added`, `Removed` e `Carried Over`, enriquece essas issues com os últimos comentários do Jira, gera o relatório executivo em inglês e envia métricas de aderência + rascunho ao Slack.

> **Arquitetura desacoplada:** este serviço é **100% independente** do NotebookLM (`Gestão do Backlog CNOOC - V2`) e do Téo Integrator. Ele comunica-se diretamente com a API REST/Agile do Jira, a API do Google Gemini (`google-genai`), o Vercel Blob e o Slack.
>
> **Human-in-the-loop:** nenhum relatório é enviado diretamente ao cliente. Os rascunhos chegam no canal interno das lideranças (**Engenharia de Software, Ciência de Dados, QA, UX/UI Design** e **Gerente de Projeto**) para revisão final.

---

## Estrutura do Projeto

```text
ddc-sprint-report-agent/
├── api/
│   ├── health.py                      # GET /api/health
│   └── webhook/
│       ├── sprint_started.py          # POST /api/webhook/sprint-started
│       └── sprint_completed.py        # POST /api/webhook/sprint-completed
├── src/
│   ├── config.py                      # Leitura centralizada de variáveis de ambiente
│   ├── jira_client.py                 # API Jira Agile/REST + paginação + parser ADF -> texto
│   ├── storage.py                     # Persistência de snapshot (Vercel Blob + fallback /tmp)
│   ├── scope_diff.py                  # Cálculo determinístico de Added / Removed / Carried Over
│   ├── auditor.py                     # Auditoria de campos vazios + validador regex DDC-XXX
│   ├── generator.py                   # Integração google-genai (Gemini, temperature=0.15)
│   └── notifier.py                    # Envio formatado para Slack Incoming Webhook
├── prompts/
│   ├── planning_report.md             # Template oficial do Sprint Planning Report
│   └── review_report.md               # Template oficial do Sprint Review Report
├── tests/
│   ├── test_scope_diff.py
│   └── test_auditor.py
├── .env.example
├── .gitignore
├── requirements.txt
├── vercel.json
└── README.md
```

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
| `SLACK_WEBHOOK_URL` | Recomendada | Incoming Webhook do canal das lideranças no Slack |
| `WEBHOOK_SECRET` | Sim | Segredo compartilhado enviado pelo Jira Automation no header `X-Webhook-Secret` |
| `BLOB_READ_WRITE_TOKEN` | Produção | Token do Vercel Blob para persistir snapshots; se vazio, usa fallback local em `/tmp/ddc_sprint_snapshots` |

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

Instale a CLI da Vercel (caso ainda não tenha) e inicie o servidor local:

```bash
npm i -g vercel
cp .env.example .env
# Edite o .env com suas credenciais locais (BLOB_READ_WRITE_TOKEN pode ficar vazio para usar /tmp)

vercel dev
```

O servidor ficará disponível em `http://localhost:3000`.

### 3. Testar o endpoint de saúde (`GET /api/health`)

```bash
curl -s http://localhost:3000/api/health | python3 -m json.tool
```

### 4. Simular o webhook `Sprint started` via `curl`

```bash
curl -X POST http://localhost:3000/api/webhook/sprint-started \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: troque-por-um-segredo-forte-aleatorio" \
  -d '{
    "sprint_id": "1234",
    "sprint_name": "DDC Q2 Sprint 6",
    "start_date": "2026-05-25T09:00:00.000Z",
    "end_date": "2026-06-05T18:00:00.000Z",
    "goal": "Deliver core infrastructure foundation and analytical reporting MVP.",
    "project_key": "DDC"
  }'
```

Esse chamado salva o baseline em `/tmp/ddc_sprint_snapshots/snapshots/DDC_sprint_1234_start.json` (ou no Vercel Blob se `BLOB_READ_WRITE_TOKEN` estiver configurado), executa a auditoria prévia, gera o Planning Report e envia ao Slack.

### 5. Simular o webhook `Sprint completed` via `curl`

```bash
curl -X POST http://localhost:3000/api/webhook/sprint-completed \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: troque-por-um-segredo-forte-aleatorio" \
  -d '{
    "sprint_id": "1234",
    "sprint_name": "DDC Q2 Sprint 6",
    "start_date": "2026-05-25T09:00:00.000Z",
    "end_date": "2026-06-05T18:00:00.000Z",
    "goal": "Deliver core infrastructure foundation and analytical reporting MVP.",
    "project_key": "DDC"
  }'
```

> **Modo degradado seguro:** se `sprint-completed` for disparado para uma sprint cujo snapshot inicial não exista (ex.: sprint iniciada antes do deploy), o serviço registra um aviso nos logs e no Slack informando que `Added` e `Removed` não puderam ser comparados via baseline, mantendo o cálculo de `Carried Over` pelo status final.

---

## Versionamento no GitHub e Deploy na Vercel

### 1. Subir para o GitHub

```bash
git init
git add .
git commit -m "feat: initial DDC Sprint Report Agent for Vercel Serverless"
git branch -M main
git remote add origin https://github.com/<sua-org>/ddc-sprint-report-agent.git
git push -u origin main
```

### 2. Importar e configurar na Vercel

1. Acesse [vercel.com/new](https://vercel.com/new) e importe o repositório `ddc-sprint-report-agent`.
2. Em **Settings → Environment Variables**, cadastre:
   - `JIRA_BASE_URL`
   - `JIRA_AUTH_STRATEGY` (`token` ou `session`)
   - Para `token`: `JIRA_USER_EMAIL` e `JIRA_API_TOKEN`
   - Para `session` (bypass SSO): `JIRA_SESSION_TOKEN` e `JIRA_XSRF_TOKEN`
   - `JIRA_PROJECT_KEY` (`DDC`)
   - `GEMINI_API_KEY`
   - `GEMINI_MODEL` (`gemini-2.5-flash`)
   - `SLACK_WEBHOOK_URL`
   - `WEBHOOK_SECRET` (gere um segredo forte, ex.: `openssl rand -hex 32`)
3. Em **Storage → Create Database → Blob**, crie um **Vercel Blob Store** e conecte-o ao projeto. A Vercel injetará automaticamente a variável `BLOB_READ_WRITE_TOKEN`.
4. Faça o **Redeploy** e valide o endpoint de saúde:
   ```bash
   curl -s https://<seu-projeto>.vercel.app/api/health
   ```
   Verifique se `jira`, `gemini`, `slack`, `webhook_secret` e `storage.vercel_blob_configured` retornam `true`.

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
   - Opcional: marque **Delay execution of subsequent rule actions until we've received a response for this web request** para visualizar o retorno HTTP 200 no Audit Log do Jira Automation.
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
- **Auditoria Prévia Determinística:** sinaliza antes da revisão qualquer issue sem responsável, sem épico pai ou sem descrição.
- **Validação Anti-Alucinação (Regex):** toda chave `DDC-\d+` citada no relatório gerado pela IA é verificada contra o conjunto oficial retornado pelo Jira (no Review, a união entre o snapshot inicial e o estado final). Qualquer chave divergente dispara um alerta explícito no topo da mensagem do Slack.
- **Baixa Temperatura (`0.15`):** garante máxima fidelidade factual aos dados do Jira.
