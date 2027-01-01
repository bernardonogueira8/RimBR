# RimBR - Pack de traduções (PT-BR para RimWorld)
<img width="637" height="358" alt="image" src="https://github.com/user-attachments/assets/a941ac91-d80f-47b9-b082-90f35da7a814" />

Projeto de engenharia de software inspirado no [RimTranslate](https://steamcommunity.com/sharedfiles/filedetails/?id=3860887426), criado para gerar **um único mod de tradução em Português do Brasil (`PortugueseBrazilian`)** cobrindo toda a coleção Steam **[My mods (`3863226092`)](https://steamcommunity.com/sharedfiles/filedetails/?id=3863226092)** (113 itens mapeados → **108 mods-alvo**, filtrando automaticamente os 4 pacotes de tradução e 1 mod deprecated) e pronto para publicação na **Oficina Steam**.

## Arquitetura do Mod Gerado (`dist/RimBR/`)

```text
dist/RimBR/
├── About/
│   ├── About.xml                     # name, author, packageId, url, supportedVersions (1.5/1.6/1.7) e loadAfter
│   ├── Preview.png                   # Capa 16:9 (< 1 MB) copiada automaticamente de assets/Preview.png
│   └── PublishedFileId.txt           # Preservado automaticamente entre builds após o 1º upload na Steam
├── LoadFolders.xml                   # <li IfModActive="pkg.do.mod">Mods/pkg.do.mod</li>
└── Mods/
    ├── oskarpotocki.vanillafactionsexpanded.core/
    │   └── Languages/PortugueseBrazilian/
    │       ├── Keyed/*.xml
    │       ├── DefInjected/<DefType>/*.xml
    │       └── Strings/**/*.txt
    └── oskarpotocki.vanillafactionsexpanded.core__req_<hash>/
        └── ...                       # Defs com MayRequire="dlc" carregam só se mod + DLC estiverem ativos
```

---

## Como Usar (Passo a Passo)

### 1. Configure o `.env`
Copie `.env.example` para `.env` e preencha:
- `RIMMOD_AUTHOR` e `RIMMOD_PACKAGE_ID` (defina antes do 1º upload na Steam — não altere o `packageId` depois de publicar!)
- `RIMWORLD_WORKSHOP_DIR`: caminho da sua pasta `steamapps\workshop\content\294100`
- `GEMINI_API_KEY` (recomendado: `gemini-3.5-flash-lite` ou `gemini-3.5-flash`) **ou** `OPENAI_API_KEY` (`gpt-4o-mini`, OpenRouter, Groq, Ollama `http://localhost:11434/v1`, etc.)

### 2. Verifique quais mods da coleção estão baixados
```powershell
py -m rimtranslate_pt scan
```
*(Para atualizar a lista caso edite a coleção `3863226092` na Steam, rode `py -m rimtranslate_pt sync-collection`.)*

### 3. Extraia as strings traduzíveis para o SQLite
```powershell
py -m rimtranslate_pt extract
```
*(Se for uso pessoal e quiser aproveitar PT-BR já embutido nos próprios mods, adicione `--seed-native-ptbr`. Para publicação 100% autoral na comunidade, recomenda-se rodar sem copiar traduções de terceiros.)*

### 4. Traduza em lotes com glossário PT-BR + auto-reparo de placeholders
Teste primeiro com 2 lotes para validar qualidade e custo:
```powershell
py -m rimtranslate_pt translate --provider gemini --max-batches 2
```
Depois traduza o restante (pode interromper com `Ctrl+C` e retomar sem perder progresso):
```powershell
py -m rimtranslate_pt translate --provider gemini --batch-size 40 --delay 0.5
```

### 5. Gere, valide e confira os relatórios
```powershell
py -m rimtranslate_pt build
py -m rimtranslate_pt validate
py -m rimtranslate_pt report
```
O `build` gera automaticamente:
- `dist/RimBR/` — mod pronto para o RimWorld
- `work/COVERAGE_REPORT.md` — tabela de cobertura por mod
- `work/STEAM_DESCRIPTION.bbcode` — descrição formatada em BBCode pronta para colar na Steam Workshop
- `work/workshop_upload.vdf` — template para atualização opcional via SteamCMD

---

## Publicação na Oficina Steam (Comunidade)

1. Copie `dist\RimBR` para `<Pasta do RimWorld>\Mods\RimBR`.
2. Abra o RimWorld → **Opções** → ative **Modo de Desenvolvimento (Development mode)**.
3. Vá em **Mods**, selecione **RimBR - Pack de traduções** e clique em **Enviar para a Oficina Steam (Upload to Steam Workshop)**.
4. Após o 1º envio, copie o arquivo `About\PublishedFileId.txt` criado pelo RimWorld para `c:\Dev\Rimword_PT\assets\PublishedFileId.txt` — o comando `build` preservará esse ID automaticamente nas próximas atualizações para atualizar o mesmo mod na Steam sem duplicar.
5. Na página da Oficina Steam, cole o conteúdo de `work\STEAM_DESCRIPTION.bbcode`, marque a tag **Translation** e defina a visibilidade como **Público**.

## Testes Automatizados
```powershell
py -m unittest discover -s tests -v
```
