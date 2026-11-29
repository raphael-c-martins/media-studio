# Histórico do Media Studio

Registro das decisões do projeto. O histórico completo de cada ferramenta antes da união está em:

- [docs/HISTORICO-media-downloader.md](docs/HISTORICO-media-downloader.md)
- [docs/HISTORICO-video-frame-extrator.md](docs/HISTORICO-video-frame-extrator.md)

---

## Diretrizes de preservação (leia antes de qualquer manutenção)

> **Nunca apagar, resetar ou recriar o banco de dados (`data/media_studio.db`) e nunca apagar os logs em `logs/`.**
>
> - Mudanças na estrutura do banco entram só como migrations novas na lista `MIGRATIONS` de `backend/app/database.py`. As existentes não são alteradas.
> - Testes usam banco e pastas temporárias. Para testar com o servidor real, use uma cópia do banco.
> - A pasta `temp/frames` guarda só cópias temporárias de vídeos enviados ao extrator e pode ser limpa pelo próprio sistema.

---

## Linha do tempo

### [29/11/2026] - Correção do bloqueio 401 e suporte resiliente a posts, fotos e carrosséis do Instagram (Issue #3)
- **Causa raiz:** links copiados de perfis no navegador (`instagram.com/<usuario>/p/...` e `/reels/...`) não eram reconhecidos por `extract_shortcode()`, o `instaloader` anônimo falhava com `401 Unauthorized` / `429` em `/graphql/query`, o extrator via `yt-dlp` abortava sem `ignore_no_formats_error` em carrosséis mistos ou fotos, e o `QueueManager` enviava Reels de volta ao `instaloader` em vez de concluir pelo `yt-dlp`.
- **Correção (`backend/app/downloads/instagram_helper.py`, `downloader.py`, `queue_manager.py`, `profile_scanner.py`, `frontend/js/downloads/downloads.js`):**
  - Normalização canônica de URLs (`/p/`, `/reel/`, `/reels/`, `/tv/` com ou sem `@usuario` no caminho).
  - Fallback automático via `yt-dlp` (`ignore_no_formats_error=True`) para prévia e download de fotos em resolução original, carrosséis mistos (fotos + vídeos com áudio MP4+AAC) e geração de `.zip`.
  - Roteamento direto de Reels do Instagram para o `yt-dlp`, mantendo qualidade, corte e extração de áudio; fallback automático para `instagram_helper` em posts sem faixas de vídeo.
  - Mensagem clara no scanner de perfil (`@usuario`) quando o Instagram limitar listagem anônima (`401`/`429`).
- **Regressão:** 5 novos testes offline em `backend/tests/test_instagram_downloads.py`.

### [26/11/2026] - Desfoque de placa com rastreamento, corte e áudio em vídeos (Issue #1 / ID-011)
- Adicionada na aba **Frames** a edição manual e offline de vídeo para o fluxo do Relíquias Itaboraí (`backend/app/frames/video_blur.py`, `video_routes.py` e `frontend/js/frames/video-blur.js`), documentada em [docs/designs/desfoque-placa-motion-track.md](docs/designs/desfoque-placa-motion-track.md).
- **Rastreamento de movimento (motion track):** desenho de múltiplas máscaras (`pixelate`, `blur` ou `solid`) sobre a prévia em tempo exato (`GET /preview?exact=true`), acompanhamento bidirecional ou *"daqui pra frente"* usando OpenCV (`TM_CCOEFF_NORMED` com janela local, contexto `1.35x`, micro-escalas e subamostragem máxima de 30 fps), correção manual por arraste/alças e opção *"Ocultar daqui"* sem interpolação fantasma em lacunas ocultas.
- **Corte, áudio e exportação MP4:** marcação de início e fim do trecho (`trim`), opção explícita de silenciar o áudio (`mute_audio`) ou preservar e re-encodar a faixa de áudio em AAC sincronizada ao corte (`AudioResampler` + `AudioFifo`), aplicação opcional do recorte/proporção (`4:5`, `contain_blur`) antes de codificar em H.264 (`yuv420p`, dimensões pares) com preservação do arquivo original.
- **Proteções e testes:** trava de sessão ativa (`VideoSession.hold()`) para impedir expiração/evicção durante operações longas, validação estrita Pydantic (`extra="forbid"`), cabeçalho anti-CSRF, limpeza automática de temporários (`ms_exp_*.mp4`) e cobertura em `tests/test_video_blur.py` e `e2e/test_frames_e2e.py`.

### [16/11/2026] - Capturas da interface adicionadas ao README
- Incluídas 4 capturas da interface web em `docs/screenshots/` (`media1.png` a `media4.png`) exibindo as abas Baixar, Frames, Histórico e Configurações com dados fictícios de demonstração no `README.md`.

### [14/11/2026] - Testes ponta a ponta (E2E) com Playwright headless e ajuste de guia em contain_blur
- Adicionada suíte E2E dedicada em `backend/e2e/` (`conftest.py` e `test_frames_e2e.py`) usando `playwright==1.64.1` (`backend/requirements-e2e.txt`), separada dos testes rápidos de backend (`testpaths = tests`) para não quebrar o CI do GitHub Actions com download de navegador.
- A suíte sobe um servidor Uvicorn temporário em porta livre de `127.0.0.1` com `MS_DATA_DIR`, `MS_LOGS_DIR`, `MS_DOWNLOADS_DIR` e `MS_TEMP_DIR` isolados, abre o Chromium estritamente em modo `headless` (reaproveitando o cache local em `%LOCALAPPDATA%\ms-playwright` sem abrir janelas visíveis), audita erros de console JS, exceções não tratadas e respostas HTTP `>= 400`, e garante encerramento limpo do navegador e do servidor temporário ao final.
- **Correção descoberta pelo Playwright real (`frontend/js/frames/frames.js`):** ao alternar **Enquadramento** para `contain_blur` com zoom anterior maior que `1.00x`, a guia laranja (`#crop-guide`) continuava aparecendo sobre a imagem apesar de o backend manter a foto inteira sem corte. Ajustado `updateCropGuide()` para ocultar a guia sempre que `contain_blur` estiver ativo para uma proporção fixa.

### [14/11/2026] - Preparo de fotos (.HEIC), EXIF e recorte por ponto focal (4:5)
- Adicionado suporte completo a fotos estáticas (`JPG`, `PNG`, `WebP`, `.HEIC`/`.HEIF`) via `pillow==13.0.0` e `pillow-heif==1.8.1`, com leitura segura de caminhos Unicode no Windows, transposição obrigatória de rotação `EXIF`, conversão de perfil de cor (ex.: `Display P3` para `sRGB`) e limite configurável contra bombas de pixels (`MS_MAX_IMAGE_PIXELS`, padrão `120000000`, nunca ilimitado).
- Adicionado recorte inteligente por ponto focal (`focus_x`, `focus_y`), `zoom` (`1.0` a `4.0`), padronização opcional de resolução para Instagram (ex.: `1080x1350` em `4:5` usando `INTER_AREA`/`INTER_LANCZOS4`), modo `contain_blur` (fundo desfocado sem cortar bordas do veículo) e avisos automáticos de geometria (`wide_crop` e `low_resolution`).
- Criadas rotas dedicadas `/api/frames/images` (upload, prévia, análise de geometria e corte sob demanda com proteção anti-CSRF), novos parâmetros de foco/zoom também nas rotas de vídeo e CLI em lote `python -m app.frames.batch_cli` (manifesto JSON ou pasta, `--dry-run`, `--strict`, pausa automática `needs_decision` em fotos `wide_crop` 16:9 sem aplicar `contain_blur` nem cortar sem decisão prévia, preservação de originais sem sobrescrita usando `unique_path` e bloqueio de pastas de sistema).
- Atualizada a interface da aba **Frames** para aceitar vídeos e fotos, arrastar o quadro de recorte no ponto focal ou clicar na imagem para posicionar o foco, ajustar zoom/encaixe/padronização e exibir avisos antes de exportar.
- Adicionada bateria de testes automatizados (`tests/test_image_frames.py` e `tests/test_frames_batch_cli.py`) cobrindo `.HEIC`, `EXIF`, bomba de pixels, CSRF, rejeição clara de `.dng`, remoção de sessões excedentes e fluxo em lote.

### [23/10/2026] - CI no GitHub e proteção de pastas no Linux

- **CI:** a cada envio, o GitHub Actions roda os 64 testes, a busca de segredos (gitleaks) e o `pip-audit` (só informativo).
- **Problema encontrado pelo CI:** a regra que impede escolher uma pasta do sistema como destino só conhecia pastas do Windows. Rodando em Linux (como no CI ou num servidor Ubuntu), `/etc`, `/usr` e outras eram aceitas. Agora também são recusadas, e os testes usam a pasta de sistema certa para cada sistema operacional.

### [22/10/2026] - Atalhos do extrator reduzidos ao básico

- **Por quê:** a regra de "One-Hand Workflow" saiu das diretrizes globais; os atalhos extras quase não eram usados e poluíam a tela com etiquetas de tecla.
- **Ficou:** espaço reproduz/pausa, setas andam um quadro e Esc fecha janelas.
- **Saiu:** botão e janela de Atalhos, teclas C, I, O, B, Z, K e ?, combinações Alt/Shift + setas e as etiquetas de tecla nos botões. Todas as funções continuam nos botões da tela.

### [22/10/2026] - União do MediaDownloader Pro e do FrameStudio no Media Studio (v2.0.0)

**Por quê:** as duas ferramentas eram usadas juntas para o Relíquias (baixar o vídeo e depois tirar frames), mas rodavam separadas, com portas, estilos e manutenção duplicados. Uma auditoria também encontrou falhas de segurança importantes no MediaDownloader.

**Histórico:** os commits dos dois repositórios foram preservados. O arquivo `media_downloader.db`, que existia no histórico do repositório antigo com a lista de downloads, foi retirado do histórico novo antes da publicação, porque o repositório novo é público. Os repositórios originais continuam intactos (arquivados).

**Arquitetura:**

- Um único servidor FastAPI (porta 8810) serve a API e a interface. Acabou o Vite e a porta separada do frontend.
- Backend dividido em `downloads/` e `frames/`, com `security.py` e `net_guard.py` compartilhados.
- Banco com tabela `schema_migrations`; o banco antigo pode ser copiado para `data/` sem conversão.
- Interface nova, única para as duas ferramentas: abas Baixar, Histórico, Frames e Configurações; identidade do Relíquias (carvão, branco e laranja sóbrio), fonte do sistema, sem emojis, sem gradientes, tema claro/escuro.
- `.zip` dos frames gerado por um módulo próprio (`core/zip.js`), no lugar da biblioteca JSZip carregada de CDN: funciona offline e permite CSP sem scripts externos.
- Removidos: módulo de resumo por IA (DeepSeek), que não tinha tela; scripts de teste soltos; os cinco temas antigos.

**Segurança corrigida:**

- O MediaDownloader escutava em `0.0.0.0` sem login. Pela rede era possível mudar a pasta de download para qualquer lugar, baixar um arquivo e mandar o Windows abri-lo. Agora: só `127.0.0.1` (rede exige token forte), bloqueio de host externo, cabeçalho obrigatório em ações, pasta de destino validada e abertura só de arquivos de mídia.
- `GET /api/settings` devolvia a chave da DeepSeek. Agora só devolve quatro campos fixos, e a gravação aceita apenas esses campos.
- A rota de miniatura buscava qualquer endereço, inclusive da rede interna (SSRF). Agora todo link externo passa por `net_guard`, inclusive em cada redirecionamento, com limite de tamanho.
- O yt-dlp rodava com verificação de certificado desligada (`nocheckcertificate`). Voltou a verificar.
- Títulos e legendas vindos dos sites eram inseridos com `innerHTML` (XSS). A interface nova monta tudo como texto.
- Extrator: upload em blocos com limite, sessões que expiram e apagam o temporário, decodificação fora do loop principal, parâmetros validados, sem CORS aberto e sem servir a pasta do projeto inteira.

**Bugs corrigidos:**

- Corte de trecho com `00:00:10` quebrava o download (o yt-dlp recebia texto em vez de segundos). Agora aceita `SS`, `MM:SS` e `HH:MM:SS`.
- Downloads que estavam na fila quando o servidor parava ficavam "baixando" para sempre. Agora viram "erro" na inicialização.
- Cancelar um download podia ser sobrescrito por "erro"; cancelar algo inexistente respondia sucesso.
- Arquivos com o mesmo nome eram sobrescritos sem aviso. Agora ganham `(2)`, `(3)`...
- Burst salvava JPEG com extensão `.png`; o formato WebP virava JPEG sem avisar.
- O botão de atalhos do extrator não abria o modal (ids trocados); Esc não fechava a visualização do frame.
- Durante a indexação, a prévia podia mostrar um quadro distante do ponto escolhido.

**Testes:** 64 testes automatizados (segurança, validação de links, modelos, pastas, rotas de histórico e configurações, banco e extrator com vídeo sintético). Fluxo testado no navegador: busca e download com corte de trecho, histórico, configurações, tema escuro, extrator com atalhos, captura, sequência e .zip.
