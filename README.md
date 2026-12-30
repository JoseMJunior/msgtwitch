# Mensagens programadas na Twitch

Aplicativo local para Windows, em Python 3.10 ou superior, sem pacotes adicionais. Inclui uma janela com tema **Dracula**, fontes **Roboto** e log de atividades, além do modo de terminal original. As mensagens saem pela conta que você autorizar no navegador.

## Abrir a interface

No Windows, dê **dois cliques em `Abrir Twitch.pyw`**, na pasta do projeto. A interface abre sem janela de terminal. Você também pode criar um atalho desse arquivo na Área de Trabalho, mantendo o arquivo original na pasta do projeto. O iniciador seleciona o Python 3.13 instalado neste computador.

Se preferir abrir pelo terminal, na pasta do projeto execute:

```powershell
py -3 twitch_gui.py
```

Se o launcher selecionar uma instalação de Python sem Tkinter ou que não abra, escolha explicitamente uma instalação completa, por exemplo `py -3.13 twitch_gui.py`. Também é possível usar `python twitch_gui.py` quando esse comando aponta para sua instalação do Python.

1. Informe o **Client ID** do aplicativo da Twitch e clique em **Conectar / trocar conta**. O valor fica oculto por padrão; use **Mostrar / Ocultar** para conferir quando precisar. Ao conectar ou começar os envios, ele volta a ficar oculto automaticamente. Na primeira vez, autorize a conta no navegador; o endereço e o código temporário aparecem em uma área separada da janela.
2. Preencha canal, mensagem, mínimo, acréscimo e **pausa após 3 envios**, além da quantidade de envios. Os tempos são informados **em minutos** e aceitam decimais com vírgula ou ponto. `0` na quantidade significa continuar até você parar; `0` na pausa remove a espera adicional entre os grupos.
3. Confira a faixa calculada e clique em **Começar**. Não há início automático ao abrir a janela.
4. Para editar durante a execução, altere mensagem e/ou tempos e clique em **Aplicar mensagem e tempos**. A mensagem vale para o próximo envio ainda não iniciado; mínimo e acréscimo valem para o próximo sorteio, e a pausa vale para o próximo grupo de 3 envios concluído. Uma espera ou pausa já iniciada mantém sua duração original.
5. Use **Parar** antes de alterar canal, Client ID ou quantidade. Uma requisição já iniciada pode terminar e será registrada antes de permitir outro início.

Os botões, campos, foco de teclado e log usam a paleta Dracula. Roboto Regular, Medium e Bold estão incluídas em `assets/fonts`, com licença OFL e atribuição. O Windows carrega as fontes somente no processo do aplicativo, sem instalação nem download em tempo de execução. Se não conseguir carregá-las, usa **Segoe UI**. A janela é redimensionável; as configurações ficam agrupadas em um formulário compacto, sem barra de rolagem e sem se esticar verticalmente. O espaço adicional fica para o log. Tab e Shift+Tab percorrem os controles, inclusive saindo do campo de mensagem.

## Configuração inicial da Twitch

1. Instale uma versão com suporte do [Python](https://www.python.org/downloads/), incluindo Tcl/Tk.
2. Acesse o [console de desenvolvedores da Twitch](https://dev.twitch.tv/console/apps). O registro de aplicativos exige e-mail verificado e autenticação de dois fatores.
3. Registre um aplicativo na categoria **Chat Bot**, com tipo de cliente **Public / Público**. Se o formulário exigir URL de redirecionamento, use `http://localhost:3000`. O fluxo Device Code usado aqui não abre servidor nessa porta.
4. Copie o **Client ID**. O programa não pede senha nem Client Secret.

As configurações válidas são salvas em `config.json`, ao lado do programa. Arquivos antigos contendo somente `client_id` continuam funcionando. `config.example.json` contém apenas valores fictícios. A variável de ambiente `TWITCH_CLIENT_ID` tem prioridade ao abrir o programa.

## Como os intervalos funcionam

- **Mínimo + acréscimo:** mínimo de `10` minutos e acréscimo de `15` produzem um sorteio entre **10 e 25 minutos**, inclusive antes da primeira mensagem. Os segundos continuam variando dentro dessa faixa.
- **Sem repetir o minuto anterior:** depois de `10 min 32 s`, o próximo intervalo não pode estar entre `10 min 00 s` e antes de `11 min 00 s`. Se sair `11 min 14 s`, o próximo exclui o minuto 11 e pode voltar ao minuto 10. Apenas o minuto do sorteio imediatamente anterior é excluído; a regra continua após as pausas e ao alterar a faixa durante a execução. Começar uma nova execução reinicia esse histórico.
- O mínimo permitido continua sendo **40 segundos** (`0,6667` minuto). Uma faixa aleatória precisa alcançar pelo menos dois valores diferentes de minutos inteiros; caso contrário, aumente o acréscimo. **Acréscimo zero mantém o modo fixo**, em que a repetição é permitida. Padrões: mínimo de 1 minuto, acréscimo de 15 minutos e 10 envios.
- Os tempos sorteados aparecem como minutos e segundos, por exemplo `10 min 32 s`, em vez de minutos decimais arredondados. Os cálculos internos preservam as frações de segundo.
- Após cada **3 mensagens confirmadas**, há uma **pausa configurável**, seguida de um novo sorteio e sua espera. O padrão continua sendo **60 minutos**. Com mínimo de 10, acréscimo de 15 e pausa de 30, o 4º envio acontece entre 40 e 55 minutos após o 3º.
- A pausa pode ser alterada com o bot rodando. A mudança vale para a próxima pausa ainda não iniciada, sem encurtar ou prolongar a atual. Parar e começar novamente reinicia a contagem do grupo de 3 mensagens.
- As esperas usam relógio monotônico e são contadas após a conclusão do envio anterior ou da pausa. Atrasos não são compensados com rajadas.
- A janela mostra o estado atual e o tempo restante. Fechá-la cancela o agendamento e aguarda eventual requisição em andamento e o registro de seu resultado. Não há execução em segundo plano depois de fechar.
- Só uma instância por pasta pode ficar aberta, incluindo o terminal. O bloqueio do sistema operacional é liberado mesmo se o processo terminar inesperadamente.

## Autorização entre execuções

A autorização é reutilizada quando ainda está válida. Access token e refresh token ficam em `twitch-auth.dat`, **protegidos pela DPAPI do Windows para o usuário atual**, separados de `config.json`. O arquivo não é portátil para outra conta do Windows. Não o publique.

Ao abrir, o aplicativo tenta restaurar e validar a autorização, sem começar os envios. Tokens expirados são renovados quando possível e os tokens atualizados são salvos. Enquanto conectado, a autorização é validada pelo menos uma vez por hora, inclusive durante pausas e com os envios parados. Uma falha temporária de rede impede envios, mas preserva o arquivo de autorização para outra tentativa. Uma autorização recusada como inválida exige reconectar.

Não é uma autorização permanente: tokens podem expirar e o usuário pode revogar o acesso. A Twitch informa que refresh tokens de clientes públicos expiram após 30 dias de sua geração; as renovações podem fornecer outro refresh token. Consulte [renovação de tokens](https://dev.twitch.tv/docs/authentication/refresh-tokens/) e [validação obrigatória](https://dev.twitch.tv/docs/authentication/validate-tokens/).

Antes de cada execução de envios, o programa testa uma renovação e salva os tokens atualizados com a mesma proteção do Windows. Se a renovação falhar, nenhum envio é agendado. Essa verificação local antecipa incompatibilidades de configuração; não garante que uma autorização não possa ser revogada depois. Não há nova tentativa automática em falhas de rede.

### Erro `missing_client_secret` na renovação

O fluxo Device Code admite aplicativos Públicos e Confidenciais. Por isso, conseguir autorizar e enviar inicialmente não garante que a renovação sem segredo será aceita. Este programa usa a configuração **Público**, que dispensa Client Secret, conforme a [documentação de Device Code](https://dev.twitch.tv/docs/authentication/getting-tokens-oauth/#device-code-grant-flow).

Se a Twitch exigir Client Secret:

1. Abra o [console de aplicativos da Twitch](https://dev.twitch.tv/console/apps) e gerencie o aplicativo correspondente ao Client ID usado no bot.
2. Confira o **Tipo de cliente / Client Type**: deve ser **Public / Público**. A categoria **Chat Bot** não define o tipo de cliente. Se o console não permitir mudar o tipo, registre um novo aplicativo Público.
3. Salve a configuração e confira o Client ID no bot. Se criou outro aplicativo, substitua o ID antigo.
4. Clique em **Conectar / trocar conta** e autorize novamente. Depois inicie os envios; a renovação será verificada antes do primeiro agendamento.

Somente clicar em Conectar novamente, mantendo a configuração incompatível, não resolve a exigência de segredo. O programa não solicita Client Secret. Se o aplicativo já estiver Público e a falha persistir após uma nova autorização, confira se o Client ID do bot corresponde exatamente ao aplicativo consultado; compartilhe apenas o diagnóstico sem credenciais para continuar a investigação.

**Conectar / trocar conta** inicia uma nova autorização no navegador. Para revogar o acesso na Twitch, use [Conexões da Twitch](https://www.twitch.tv/settings/connections), na seção de outras conexões. Não basta apagar um arquivo para revogar o acesso remoto.

## Log diário em Markdown

O programa grava arquivos como `twitch-log-2026-12-21.md` **na própria pasta do projeto**, independentemente da pasta de onde foi iniciado. São arquivos UTF-8, com uma lista de eventos contendo data, horário, fuso local do Windows, tipo de evento e detalhes. Cada linha guarda seus detalhes em JSON para preservar corretamente mensagens com aspas, barras ou outros caracteres.

São registrados abertura, início, parada, alterações aplicadas, intervalos sorteados, pausas, conexão, renovação e erros. Envios confirmados incluem horário, conta, canal e mensagem. A janela exibe os mesmos acontecimentos com cores e horários; carrega os 200 registros mais recentes do dia ao abrir e mantém até 600 linhas recentes em memória. As atualizações são processadas em pequenos lotes para preservar a resposta da janela. O arquivo mantém os detalhes completos do dia atual entre execuções.

Na mudança de data, o arquivo do dia encerrado é substituído por um cabeçalho de data e apenas três métricas:

```text
Total de mensagens confirmadas: 12
Frequência média: 0.5000 mensagens/h
Tempo médio entre mensagens: 3600.00 s
```

- A frequência considera **o dia inteiro**, normalmente `total / 24`, incluindo o tempo em que o bot estava parado. Se o fuso local tiver um dia de 23 ou 25 horas, usa a duração real desse dia.
- O tempo médio considera os intervalos entre envios consecutivos **do mesmo dia**, incluindo pausas automáticas e períodos com o aplicativo parado. Com zero ou uma mensagem, mostra `não disponível`.
- A virada é verificada mesmo durante espera, pausa ou sem envios ativos na janela. O log visual é limpo para mostrar o novo dia. Se o programa estiver fechado, os dias pendentes são consolidados na próxima abertura.
- O arquivo consolidado não conserva conta, canal, mensagens ou eventos individuais. Não são criadas cópias desses detalhes. A substituição é atômica e pode ser repetida com segurança.
- Arquivos antigos inválidos são preservados e sinalizados na janela. Um diário atual inválido ou falha de gravação impede novos envios. Corrija o problema antes de continuar.
- Uma mensagem só entra no total depois de confirmação da Twitch. Se a resposta se perder, ela pode ter chegado ao chat e ficará sem confirmação local. Não há repetição automática.

O relógio e o fuso do Windows determinam a data dos arquivos. Mantenha-os corretos. Não altere manualmente o diário enquanto o aplicativo estiver aberto.

### Diagnóstico de falhas

Quando uma operação falha, os envios são interrompidos e a janela continua disponível. A mensagem mostra uma referência de erro para localizar o mesmo evento no diário `twitch-log-AAAA-MM-DD.md`. A janela também exibe os detalhes ao carregar novamente os registros do dia.

Erros HTTP informam o status, a operação (por exemplo, **renovar autorização**, **validar autorização** ou **enviar mensagem**) e o endpoint, sem parâmetros de URL. Motivos conhecidos, como `invalid_refresh_token`, recebem uma explicação e orientação de recuperação. Um HTTP 400 durante a renovação não significa que a mensagem do chat foi recusada: confira a operação no diagnóstico. Se o token de renovação for recusado, use **Conectar / trocar conta** e autorize novamente; os envios só voltam ao iniciar uma nova execução.

O diário inclui a referência, o tipo da exceção, a etapa do agendamento, os códigos reconhecidos e a origem no código (nome do arquivo, linha e função). Falhas de rede distinguem timeout, DNS, HTTPS e resposta interrompida quando essas informações estão disponíveis. Exceções inesperadas mostram apenas o tipo e a origem, sem seu texto potencialmente sensível.

Não são registrados cabeçalhos, tokens, corpos HTTP, variáveis locais ou respostas remotas livres. Motivos não reconhecidos são identificados como tal e têm o conteúdo omitido. Não há tentativa automática de repetir envios ou renovações. Confira o chat antes de reiniciar após uma falha de rede: uma mensagem sem confirmação local pode ter chegado.

O modo de terminal também registra o diagnóstico no diário. As regras de consolidação diária continuam valendo: guarde o evento de erro antes da virada do dia caso precise investigá-lo depois, removendo conta, canal e mensagens antes de compartilhar. Logs antigos que guardaram apenas “Requisição recusada” não permitem recuperar retroativamente o motivo remoto.

## Modo de terminal

O comando original continua disponível, com entrada de intervalo **em segundos**:

```powershell
py -3 twitch_chat.py
```

O terminal mantém a confirmação final com `s` e usa o mesmo agendamento, proteção de autorização e diário. Nesse modo, o acréscimo continua em 15 minutos e a pausa em 60 minutos; a edição da pausa fica disponível na interface visual. Use Ctrl+C para parar; uma mensagem em trânsito pode terminar. O modo de terminal não inicia o painel visual.

## Regras do chat e privacidade

- A mensagem deve ter entre 1 e 500 caracteres, em uma linha, sem caracteres de controle. Emojis são aceitos.
- Os limites da Twitch, modo lento e regras de moderação continuam valendo. Várias janelas ou mensagens manuais também somam tráfego da conta.
- O bot envia ao canal informado, independentemente de a transmissão estar ao vivo. Não precisa manter a página da live aberta.
- Em **Shared Chat**, a Twitch pode distribuir a mensagem aos outros canais da sessão. O aviso aparece na interface e no terminal.
- Em erro de rede, HTTP 429, recusa ou resposta inesperada, a execução para. Não repete automaticamente envios com resultado inconclusivo.
- O programa só usa os endpoints HTTPS oficiais da Twitch para autorização e chat. Bloqueia redirecionamentos, limita respostas a 64 KiB e mantém a validação de certificados.
- Não há telemetria nem coleta do chat. A conta, o canal e a mensagem enviada ficam visíveis na Twitch. Os logs locais incluem esses dados enquanto o dia está detalhado; evite mensagens com dados privados.
- Tokens e códigos de autorização não são gravados nos diários nem no log visual. O código temporário aparece apenas na área de conexão ou no terminal durante a autorização. Não compartilhe capturas de códigos ativos.

Documentação oficial: [Device Code](https://dev.twitch.tv/docs/authentication/getting-tokens-oauth/#device-code-grant-flow), [registro de aplicativo](https://dev.twitch.tv/docs/authentication/register-app/) e [envio de mensagens](https://dev.twitch.tv/docs/api/reference/chat#send-chat-message).

## Verificação local

```powershell
py -3 -m unittest -v
```

Os testes de integração usam respostas e relógios simulados, sem login ou envio real. Cobrem agendamento, alterações ao vivo, cancelamento, pausas, persistência protegida, consolidação diária, médias, erros de escrita e compatibilidade do terminal. Os testes da janela não iniciam o worker nem acessam a Twitch e verificam disposição dos controles com escalas Tk equivalentes a 100%, 125% e 150%. A verificação real de DPAPI só roda no Windows; testes de janela são ignorados se não houver display Tk.

## Arquivos locais e Git

O `.gitignore` exclui `config.json`, `twitch-auth.dat`, diários `twitch-log-AAAA-MM-DD.md`, bloqueio de instância e temporários. Publique os módulos Python, testes, documentação, exemplo de configuração e `assets/fonts` com sua licença. Nenhum push ou repositório remoto é criado pelo aplicativo.

Antes de publicar, confira `git status --short --ignored` e os arquivos preparados. O `.gitignore` não remove arquivos já rastreados nem limpa histórico anterior.
