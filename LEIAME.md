# ARDOR: sistema fuzzy de risco composto de calor e fumaça (Marabá-PA)

Projeto 1 de Inteligência Artificial (Prof. Dr. Elton Alves, Unifesspa). Equipe: João Vitor Barros e Luiz Antônio Machado.

O ARDOR estima o risco à saúde de uma atividade ao ar livre considerando calor e fumaça (PM2.5) juntos, para uma pessoa específica. É um sistema fuzzy Mamdani hierárquico com 3 estágios e 77 regras, feito do zero em NumPy.

- **Página interativa:** https://ardor-maraba.vercel.app (versão 1, sem a parte de hardware)
- **Artigo:** `artigo/ARDOR_artigo_IEEE.pdf`
- **Prévia dos slides:** `slides/previa_canva/`

## Estrutura

### Versão 1: sistema fuzzy, análise e artigo

| Arquivo ou pasta | Conteúdo |
|---|---|
| `codigo/ardor.py` | Motor fuzzy Mamdani hierárquico (FIS-1, FIS-2, FIS-3, 77 regras) |
| `codigo/resultados.py` | Roda 2024 inteiro, gera `dados/estatisticas.json`, `dados/diario_2024.json` e as figuras 1 a 6 |
| `codigo/gerar_artigo.py` | Gera o artigo IEEE em `.docx` |
| `codigo/figuras_slides.py` | Gera `figuras/f7` (IQAr × ARDOR diário) e `f8` (horas seguras por mês) para os slides 12 e 13 |
| `artigo/` | `ARDOR_artigo_IEEE.docx` (editável) e `.pdf` |
| `web/template.html`, `web/build.py` | Fonte da página; `build.py` gera `index.html` |
| `web/index.html` | Interface interativa (abre direto no navegador) |
| `web/engine.js` | Mesmo motor em JavaScript (diferença máxima de 10⁻¹² em relação ao Python em 300 casos) |
| `dados/` | Dados horários de 2024 (Open-Meteo: PM2.5 do CAMS, temperatura e umidade do ERA5), resultados e previsão capturada (`prev_*.json`) |
| `figuras/` | Figuras do artigo e dos slides |
| `slides/` | Roteiro de fala, notas do apresentador e prévia dos slides |

### Versão 2: hackathon (sensor, previsão e semáforo)

| Arquivo | Conteúdo |
|---|---|
| `hackathon/bridge.py` | Servidor local: serve a página, lê o sensor pela USB (ou simula um "hardware virtual"), roda o ARDOR e comanda o semáforo, com histerese, debounce, override por PIN, log de auditoria e exportação |
| `hackathon/ml_model.py` | Regressão ridge em NumPy que prevê temperatura e carga para +1 h e +3 h e detecta anomalias; treinada com 2024 |
| `hackathon/ml_weights.json` | Pesos treinados e métricas de validação |
| `hackathon/atualizar_snapshot.py` | Baixa uma previsão nova da Open-Meteo para `dados/prev_*.json` |
| `hackathon/firmware/ardor_node.ino` | Firmware para Arduino Uno ou ESP32 (DHT22, DHT11 ou BME280; LEDs, buzzer e relé) |
| `hackathon/firmware/WIRING.md` | Pinagem, bibliotecas e protocolo serial |

Validação do modelo de previsão (últimos 20 % de 2024):

| Previsão | Erro médio absoluto | R² |
|---|---|---|
| Temperatura +1 h | 0,43 °C | 0,95 |
| Temperatura +3 h | 0,82 °C | 0,85 |
| Carga ambiental +1 h | 3,6 | 0,72 |
| Carga ambiental +3 h | 5,2 | 0,50 |

## Como rodar

Instale as dependências (Python 3.10 ou mais novo):

```bash
pip install -r requirements.txt
```

### Versão 1

```bash
python codigo/resultados.py
python codigo/gerar_artigo.py
python web/build.py
```

Depois, abra `web/index.html` no navegador.

### Versão 2

```bash
python hackathon/atualizar_snapshot.py
python web/build.py
python hackathon/bridge.py
```

Abra http://127.0.0.1:8000/ e vá até a seção "Telemetria, ML, Automação e Segurança". Sem placa conectada, o servidor usa o hardware virtual. Para usar o sensor físico, grave `hackathon/firmware/ardor_node.ino` na placa (veja `WIRING.md`), conecte pela USB e escolha a porta COM na página.

Opções do servidor:

- `--port 8080` muda a porta (padrão 8000).
- `--pin 1234` ou a variável de ambiente `ARDOR_PIN` define o PIN do override manual. O padrão é `2023`; troque antes de usar fora de uma demonstração.

Para treinar o modelo de previsão de novo:

```bash
python hackathon/ml_model.py
```

## Dados

Open-Meteo para Marabá (lat −5,37, lon −49,12), ano de 2024: PM2.5 do CAMS (Copernicus), temperatura e umidade do ERA5.
