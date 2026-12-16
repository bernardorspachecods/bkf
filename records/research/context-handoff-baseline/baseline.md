# Base antes do handoff na aprovação e do limiar de 30%

Medida a 2026-12-16, antes de duas mudanças: `bkf plan approve` passa a abrir a
sessão de execução (handoff sempre que um plano é aprovado), e a compactação
automática desce de 36% para 30% da janela de 1M (aviso de 31% para 25%).

Janela: sessões criadas de 2026-12-02 a 2026-12-15 (14 dias).

| Medida | Antes |
|---|---:|
| Sessões | 750 |
| Peso total | 2144 M (153,1 M/dia) |
| Sessões de coordenador (lançaram unidades) | 122 |
| Peso dos coordenadores | 756 M (mediana 4,8 M por sessão) |
| Peso dos subagentes desses coordenadores | 693 M |
| Compactações automáticas por coordenador | 0,86 |
| Contexto no 1.º lançamento de unidade (mediana) | 138k |
| Pedidos de coordenador acima de 200k | 40% |

Peso: equivalentes de tokens de entrada, como no session-review (não é dinheiro).

A simulação feita antes da mudança previa: o limiar de 30% poupa 3–5% do peso
total; o handoff na aprovação poupa ~7% do peso dos coordenadores. Somados, 5–7%
do peso total. O contexto no 1.º lançamento deve descer para perto de 40k.

## Comparar depois

Correr para uma janela de igual duração depois da mudança e pôr lado a lado:

    python3 -I records/research/context-handoff-baseline/measure.py <desde> <até>

O volume de trabalho muda de semana para semana: compara as medidas por sessão
de coordenador e o contexto no 1.º lançamento, não só o peso total.
