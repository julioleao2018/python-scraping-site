# python-scraping-site

Scraper em Python para coletar dados de animes/episódios e gerar JSON para import em lote.

- Entrada: URL(s) de página de anime
- Saída: JSON no schema `legacy` (simples) **ou** `import` (pronto para ingestão em API)
- Extra (opcional): extração de `embed_url` a partir da página do episódio (HTML estático)

## Requisitos

- Python 3.x
- Dependências em `requirements.txt`

## Instalação

Recomendado usar o venv do projeto:

```powershell
# na raiz do projeto
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Uso

### Schema `import` (recomendado para cadastro em lote)

Gera uma **lista** de animes com `seasons[]` e `episodes[]`.

```powershell
.\.venv\Scripts\python.exe main.py --schema import --progress \
  --url "https://animesonlinecc.to/anime/jujutsu-kaisen-hd/" \
  --out import.json \
  --extract-embed \
  --allow-domain animesonlinecc.to \
  --allow-embed-domain www.blogger.com
```

Para baixar as imagens e trocar as URLs por paths locais (ex.: `assets/jujutsu-kaisen-hd/...`):

```powershell
.\.venv\Scripts\python.exe main.py --schema import --progress --download-assets \
  --assets-dir assets \
  --url "https://animesonlinecc.to/anime/jujutsu-kaisen-hd/" \
  --out import.json \
  --extract-embed \
  --allow-domain animesonlinecc.to \
  --allow-embed-domain www.blogger.com
```

Observações importantes:

- Episódios **sem `embed_url` são ignorados** no schema `import`.
- Um mesmo episódio pode gerar **mais de um item** (ex.: `dublado` e `legendado`) quando a página expõe mais de uma opção.

Juntar temporadas (URLs separadas):

- Se o site tiver uma URL por temporada, passe as URLs na ordem e use `--merge-seasons` para gerar **um único anime** com `seasons` 1..N.

```powershell
\.\.venv\Scripts\python.exe main.py --schema import --merge-seasons --progress \
  --url "<URL_TEMPORADA_1>" \
  --url "<URL_TEMPORADA_2>" \
  --out import.json \
  --extract-embed \
  --allow-domain animesonlinecc.to \
  --allow-embed-domain www.blogger.com
```

Campos opcionais do schema `import`:

```powershell
.\.venv\Scripts\python.exe main.py --schema import \
  --url "<URL_DO_ANIME>" \
  --year 2026 --rating 8.5 --format series --published \
  --genre acao \
  --genre-json '{"name":"Aventura","slug":"aventura"}'
```

### Schema `legacy`

Gera um objeto com `title`, `cover` e `episodes[]`.

```powershell
.\.venv\Scripts\python.exe main.py --schema legacy --progress \
  --url "https://animesonlinecc.to/anime/jujutsu-kaisen-hd/" \
  --max-episodes 3 \
  --out anime.json
```

## Flags principais

- `--url <URL>`: URL da página do anime (repetível)
- `--urls-file <arquivo>`: arquivo texto com 1 URL por linha
- `--out <arquivo.json>`: caminho do JSON de saída
- `--max-episodes N`: limita a quantidade de episódios por anime
- `--schema legacy|import`: escolhe o formato de saída
- `--progress` / `--no-progress`: liga/desliga barra de progresso
- `--download-assets`: baixa imagens (capas/thumbs) e troca URLs por paths locais tipo `assets/<slug>/...`
- `--assets-dir <pasta>`: pasta base dos assets (default: `assets`)

### Extração de embed (segurança)

A extração de `embed_url` é opcional e tem travas de segurança:

- `--extract-embed`: habilita tentar extrair embed
- `--allow-domain <dominio>`: libera extração **apenas** para páginas de episódio nesses domínios
- `--allow-embed-domain <dominio>`: libera aceitar embed **cross-domain** (ex.: `www.blogger.com`)

Exemplo para o caso do Blogger:

```powershell
.\.venv\Scripts\python.exe main.py --schema import --extract-embed \
  --allow-domain animesonlinecc.to \
  --allow-embed-domain www.blogger.com \
  --url "<URL_DO_ANIME>"
```

CMD

```python main.py --schema import --progress --url "https://animesonlinecc.to/anime/gachiakuta/" --out gachiakuta-import.json --extract-embed --allow-domain animesonlinecc.to --allow-embed-domain www.blogger.com --download-assets --assets-dir assets
```

## Dicas de execução no Windows (PowerShell)

- Se você rodar com `python main.py ...` e seu Python global estiver com pacotes quebrados, use sempre o Python do venv:

```powershell
.\.venv\Scripts\python.exe main.py --help
```

## Estrutura do projeto

- `main.py`: script principal/CLI
- `requirements.txt`: dependências

