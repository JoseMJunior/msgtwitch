# Mensagens programadas na Twitch

Script interativo em Python 3.10 ou superior, sem pacotes adicionais. Você escolhe o canal, a mensagem, o intervalo e a quantidade de envios. A mensagem sai pela conta que você autorizar no navegador.

## Configuração inicial

1. Instale uma versão atualizada e com suporte do [Python](https://www.python.org/downloads/), 3.10 ou superior.
2. Entre no [console de desenvolvedores da Twitch](https://dev.twitch.tv/console/apps). A Twitch exige e-mail verificado e autenticação de dois fatores para registrar um aplicativo.
3. Clique em **Register Your Application**. Escolha um nome, a categoria **Chat Bot** e o tipo de cliente **Public / Público**. Se o formulário pedir uma URL de redirecionamento, use `http://localhost:3000` e adicione-a. O fluxo usado aqui não precisa abrir um servidor nessa porta.
4. Depois de criar o aplicativo, clique em **Manage** e copie o **Client ID**. O programa não utiliza Client Secret nem pede sua senha.

## Executar no Windows

Abra um terminal nesta pasta e execute:

```powershell
py twitch_chat.py
```

Se o comando `py` não existir, tente `python twitch_chat.py`.

Exemplo do que preencher:

```text
Link da live ou nome do canal: https://www.twitch.tv/{canal}
Mensagem: Olá, pessoal!
Intervalo mínimo em segundos (mínimo 40; 600 = 10 min; aceita decimais, como 40,5) [60]: 600
Quantidade de envios (0 = até você parar) [10]: 5
Client ID: cole aqui o Client ID do seu aplicativo
```

O navegador abre a autorização da Twitch. Entre com a conta que deve enviar as mensagens e autorize a permissão de escrita no chat. Se o navegador não abrir, acesse o endereço mostrado no terminal e informe o código, se necessário.

**Nenhuma mensagem é enviada antes da confirmação final.** Após autorizar e localizar o canal, confira o resumo com a conta, canal, mensagem, faixa de intervalos, pausa, quantidade e aviso de Shared Chat. Digite `s` para começar; Enter, `n` ou qualquer outra resposta cancela.

O intervalo informado é o **mínimo**. O bot acrescenta 15 minutos para definir o máximo e sorteia um novo tempo dentro dessa faixa antes de cada envio, **inclusive o primeiro**. No exemplo, `600` segundos equivalem a 10 minutos, então cada espera será sorteada entre **10 e 25 minutos**, podendo incluir frações de minuto. Os sorteios são independentes e podem repetir um valor.

Após cada grupo de **3 mensagens enviadas**, o bot faz uma **pausa de 1 hora sem enviar mensagens**. Ao terminar a pausa, sorteia e aguarda o próximo intervalo antes de enviar novamente. Com o mínimo de 10 minutos, o 4º envio acontece entre **1h10 e 1h25 após o 3º**; a mesma regra vale entre o 6º e o 7º, o 9º e o 10º, e assim por diante. O intervalo é contado a partir da conclusão do envio anterior; depois de uma pausa, a partir do fim dela. Atrasos não são compensados com rajadas. Ao atingir a quantidade solicitada, o programa termina sem aguardar outra pausa ou intervalo.

Use `0` na quantidade para continuar até pressionar **Ctrl+C**. Não há teto de quantidade. Há aviso inicial para quantidade maior que 100 ou contínua e um aviso adicional, uma única vez, antes da 101ª mensagem; esses avisos **não interrompem** a execução. O computador precisa permanecer ligado, com o programa em execução e acesso à internet.

O Client ID é solicitado somente quando não existe um valor salvo. Depois da primeira autorização bem-sucedida, o script salva esse ID automaticamente em `config.json`, ao lado de `twitch_chat.py`, e o reutiliza nas próximas execuções, mesmo se você abrir o terminal em outra pasta. Ele pode ser salvo mesmo se você cancelar a confirmação final; nenhuma mensagem terá sido enviada. Para trocar de aplicativo, edite o campo `client_id` desse arquivo ou apague `config.json` e execute novamente. Se preferir configurar antes, copie `config.example.json` para `config.json` e substitua `SEU_CLIENT_ID` pelo ID do seu aplicativo.

Você também pode definir o Client ID no terminal; esse valor tem prioridade sobre o arquivo salvo:

```powershell
$env:TWITCH_CLIENT_ID = "SEU_CLIENT_ID"
py twitch_chat.py
```

Os tokens ficam somente na memória. Cada execução pede uma nova autorização; durante os intervalos, o script verifica a sessão em esperas de até 60 segundos, renova o token quando necessário e valida a autorização pelo menos uma vez por hora. Falhas de validação ou renovação encerram os envios. O relógio usado para os intervalos é monotônico, independente de ajustes no relógio do Windows.

## Comportamento do chat

- O intervalo mínimo é informado **em segundos**, com padrão de 60 e mínimo de **40 segundos**. Aceita decimais com vírgula ou ponto: `40`, `40,5` ou `600`. Valores não finitos e menores que 40 são recusados. Cada espera varia entre esse mínimo e o mínimo + 900 segundos (15 minutos).
- Há uma pausa adicional de **1 hora a cada 3 envios**, seguida de um novo intervalo sorteado. O terminal mostra quando a pausa começa e o tempo sorteado para cada envio. A sessão continua sendo verificada e renovada durante as esperas e pausas.
- A mensagem pode ter até 500 caracteres, em uma linha, sem caracteres de controle de terminal. Emojis são aceitos.
- O mínimo de 40 segundos vale por execução. Várias janelas e mensagens manuais somam tráfego na conta. O modo lento pode exigir intervalo maior; os limites locais não garantem que a Twitch ou a moderação aceitem os envios.
- As regras e a moderação do canal continuam valendo. O script interrompe os envios quando a Twitch recusa uma mensagem, inclusive por modo lento, restrição a seguidores/inscritos, timeout ou banimento. Use uma frequência aceita pelo canal.
- O script não verifica se a transmissão está ao vivo: envia ao chat do canal informado enquanto estiver executando.
- Se o canal estiver em uma sessão de **Shared Chat**, a Twitch distribui a mensagem aos outros canais da sessão. Com o token de usuário utilizado aqui, não é possível limitar o envio ao canal de origem usando `for_source_only`. O aviso aparece antes da confirmação, independentemente de haver Shared Chat ativo.
- Em erro de rede, HTTP 429, recusa ou resposta inesperada, o programa para. Não repete automaticamente um envio cuja resposta se perdeu, pois a mensagem pode já ter chegado. Pode haver uma mensagem em trânsito ao pressionar Ctrl+C.
- Não é necessário deixar a página da live aberta.

Documentação oficial: [registro do aplicativo](https://dev.twitch.tv/docs/authentication/register-app/), [autorização Device Code](https://dev.twitch.tv/docs/authentication/getting-tokens-oauth/#device-code-grant-flow), [envio de mensagens](https://dev.twitch.tv/docs/api/reference/chat#send-chat-message).

## Segurança e privacidade

- O programa se comunica com `https://id.twitch.tv/oauth2/` para autorizar, validar e renovar a sessão, e com `https://api.twitch.tv/helix/` para localizar o canal e enviar mensagens. Esses endpoints recebem o Client ID e, conforme a operação, os códigos temporários, tokens, identificação da conta/canal e a mensagem. O navegador abre a página oficial de ativação da Twitch.
- Não há telemetria, coleta do chat nem envio de arquivos locais pelo código. A mensagem publicada, o nome da conta e o canal ficam visíveis na Twitch; evite enviar informações privadas.
- O script não pede senha ou Client Secret, não salva access token nem refresh token e não cria logs. O único dado salvo é o Client ID. Ele é um identificador público, conforme a [documentação da Twitch](https://dev.twitch.tv/docs/authentication/register-app/), mas cada usuário deve configurar seu próprio aplicativo.
- O cliente HTTP aceita apenas os destinos HTTPS oficiais e bloqueia redirecionamentos. A validação de certificados permanece ativa. O endereço de ativação é validado antes de abrir o navegador. Respostas HTTP têm limite de 64 KiB; respostas malformadas são recusadas. Textos livres de erro remoto não são exibidos.
- O terminal mostra a conta, mensagem, canal, endereço e código temporário de ativação. Não compartilhe gravações ou capturas com códigos de autorização ativos. Capturas e redirecionamentos de saída feitos por você podem persistir esses dados fora do script.
- Para revogar a autorização, abra [Conexões da Twitch](https://www.twitch.tv/settings/connections), encontre o aplicativo em **Outras conexões** e clique em **Desconectar**. Se um token ou Client Secret for exposto por outro meio, revogue a autorização ou gere um novo segredo; apagá-lo de um arquivo não o invalida.

## Publicar no GitHub

Publique `twitch_chat.py`, `test_twitch_chat.py`, `README.md`, `.gitignore` e `config.example.json`. Mantenha `config.json` local. O `.gitignore` também exclui arquivos `.env`, chaves privadas, ambientes Python, caches, logs e backups comuns; permite `.env.example` e não oculta todos os arquivos JSON. Exemplos devem conter somente valores fictícios.

Depois de inicializar seu repositório Git e antes do primeiro commit, confira:

```powershell
git check-ignore -v config.json
git status --short --ignored
git ls-files
git diff --cached
```

Confira todos os nomes e o conteúdo preparado, sem compartilhar saídas com possíveis segredos. O `.gitignore` não remove arquivos já rastreados nem limpa commits antigos. Se o projeto tiver histórico em outra pasta, revise esse histórico separadamente antes de torná-lo público. Nenhum repositório remoto ou push é criado pelo programa.

## Verificação local

```powershell
py -m unittest -v
```

Os testes usam relógio, sorteios e respostas simulados, bloqueiam conexões de rede e não fazem login nem enviam mensagens reais. Cobrem intervalos aleatórios desde o primeiro envio, pausas recorrentes a cada 3 mensagens, término sem espera extra, confirmação, limites, avisos de volume, cancelamento, redirecionamentos, renovação e revogação, esperas longas, respostas malformadas e proteção de credenciais na saída e na configuração.
