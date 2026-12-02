# ARDOR · Hackathon Acadêmico FEC (EC-2023, 02/12/2026)

**Equipe:** João Vitor Barros (representante) e Luiz Antônio Machado
**Tema:** Sistemas de Monitoramento Ambiental e Tomada de Decisão
**Apresentação:** `hackathon/apresentacao/slides.html` (abre offline; setas ou clique para navegar, F para tela cheia)

## 1. Problema ambiental

Em Marabá-PA, de agosto a dezembro, o calor da estação seca e a fumaça das queimadas chegam ao mesmo tempo. O IQAr avalia só a fumaça e o índice de calor avalia só o calor. Em 2024 houve 85 dias com PM2.5 acima do limite da OMS, 84 deles também com calor em nível de cautela, e 30 dias em que o IQAr dizia "boa" ou "moderada" enquanto a carga combinada de calor e fumaça era alta.

**Decisão apoiada:** uma pessoa (ex.: criança em educação física) pode fazer uma atividade ao ar livre agora?

## 2. Arquitetura

```
Sensor DHT11 → Arduino Uno / ESP32 (ardor_node.ino)
        │  USB serial 115200: DATA:T=..,U=..,CHK=..
        ▼
bridge.py (notebook, 127.0.0.1:8000)
  1. Segurança: sintaxe → checksum → faixa física → variação máxima
  2. IA: fuzzy Mamdani (calor → carga ambiental → risco pessoal, 77 regras)
  3. ML: previsão +1 h/+3 h e detector de anomalias
  4. Automação: máquina de estados, histerese, debounce, override por PIN
        │                                   ▲
        │ CMD:NIVEL=n,MODE=AUTO              │ PM2.5: API Open-Meteo (CAMS)
        ▼                                   │
LEDs verde/amarelo/vermelho, buzzer, relé    Painel web: conduta, regras, previsão, auditoria
```

O diagrama desenhado está no slide 4.

## 3. Síntese das disciplinas

| Disciplina | Contribuição na solução | Onde está |
|---|---|---|
| Microeletrônica | Sensor DHT11 (temperatura e umidade), placa, LEDs, buzzer e relé; firmware com protocolo serial e checksum | `firmware/ardor_node.ino`, `firmware/WIRING.md` |
| Automação Industrial | Máquina de estados que aciona os atuadores pelo nível de risco; histerese de 3 pontos na descida e debounce de 2 leituras; override manual | `bridge.py` |
| Segurança de Sistemas | Validação de sintaxe, checksum comparado em tempo constante, faixa física, detecção de salto impossível (spoofing), PIN no override, log de auditoria exportável, servidor só em localhost | `bridge.py` |
| Inteligência Artificial | Sistema fuzzy Mamdani hierárquico (3 estágios, 77 regras) que combina calor, fumaça, vulnerabilidade e esforço em risco e conduta | `codigo/ardor.py` |
| Aprendizagem de Máquina | Regressão ridge que prevê temperatura e carga em +1 h e +3 h (validação: R² 0,95 e 0,85 para temperatura; 0,72 e 0,50 para carga) e detecta anomalias a 2,2σ e 3,2σ | `ml_model.py`, `ml_weights.json` |

## 4. Análise de riscos (Segurança de Sistemas)

| Ameaça | Mitigação implementada | Risco residual |
|---|---|---|
| Leitura corrompida no cabo | Sintaxe + checksum XOR | Baixo |
| Valor forjado na serial (spoofing) | Faixa física + variação máxima entre leituras | Médio: XOR não autentica; quem conhece o protocolo recalcula o checksum |
| Desligar o alarme sem autorização | PIN (comparação em tempo constante) + registro de cada tentativa | Médio: PIN fixo e sem limite de tentativas |
| Acesso remoto ao painel | Servidor escuta só em 127.0.0.1 | Baixo; sem TLS, aceitável só em localhost |
| Queda da internet | Cópia offline do PM2.5 (02/12/2026) | Baixo; dado pode estar defasado |
| Oscilação forçada do semáforo | Histerese + debounce | Baixo |

## 5. Registro de testes

Preencher durante o teste (14h–17h) e anexar o CSV/JSON exportado pelo painel.

| # | Teste | Resultado esperado | Resultado obtido | Evidência |
|---|---|---|---|---|
| 1 | Placa conectada, leitura no painel | Pacote a cada 2 s, fonte "Sensor Físico" | | print |
| 2 | Aquecer o sensor com a mão | T sobe, risco sobe, LED muda de cor | | print/vídeo |
| 3 | Leitura perto do limiar | Semáforo não oscila (histerese/debounce) | | log |
| 4 | Botão "Testar Ataque / Spoofing" | Pacote rejeitado e registrado | | log |
| 5 | Override com PIN errado | Negado e registrado | | log |
| 6 | Override com PIN certo | Nível manual aplicado e registrado | | log |
| 7 | Sem internet | PM2.5 vem da cópia offline | | print |
| 8 | Exportar CSV e JSON | Arquivos baixados com o histórico | | arquivos |

## 6. Limitações e melhorias futuras

**Limitações**
- PM2.5 vem da API Open-Meteo, porque o laboratório não tem sensor de particulados (a cópia offline só entra se a rede cair).
- O DHT11 tem precisão limitada (±2 °C, ±5 % de umidade) e lê no máximo uma vez por segundo.
- As regras fuzzy não foram calibradas com dados de saúde locais.
- Checksum XOR não autentica a origem; PIN fixo; HTTP local sem TLS.
- A previsão da carga em +3 h ainda é fraca (R² 0,50).

**Melhorias**
- Sensor de PM2.5 (ex.: PMS5003) e DHT22 ou BME280 no próprio nó.
- Comunicação por Wi-Fi com MQTT sobre TLS e HMAC com chave por dispositivo.
- Limite de tentativas no PIN e perfis de usuário.
- Retreinar o modelo com os dados coletados no campus.
- Rede de nós em escolas de Marabá.
