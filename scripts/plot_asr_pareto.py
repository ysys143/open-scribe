"""Draw cost against error for the recognisers compared in docs/research/2026-12.

usage: python scripts/plot_asr_pareto.py docs/research/2026-12/asr-pareto.json OUT.png   (needs matplotlib; macOS font)
The data file holds every point; how each was measured is in the two comparison documents beside it.
"""
import json,sys
from pathlib import Path
DATA=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
rows={k:[[(q["name"],q["krw_per_hour"],q["low"],q["high"],q["error_percent"],q["kind"]) for q in p] for p in v] for k,v in DATA["rows"].items()}


def front(p):
    out=[];best=1e9
    for q in sorted(p,key=lambda q:(q[1],q[4])):
        if q[4]<best-1e-9:out.append(q);best=q[4]
    return out
import matplotlib;matplotlib.use('Agg')
import matplotlib.pyplot as plt
plt.rcParams.update({'font.family':'Apple SD Gothic Neo','axes.unicode_minus':False})
COL={'api':'#257de0','mix':'#00b894','local':'#f47230'};MK={'api':'o','mix':'D','local':'s'}
fig,ax=plt.subplots(4,3,figsize=(17,21.5),facecolor='white')
MAN={('real',0,'OpenAI'):(9,5,'left'),('ko',0,'OpenAI'):(9,5,'left'),('full',0,'OpenAI'):(9,-16,'left'),('real',2,'Apple Speech +P'):(-9,-3,'right'),('real',2,'Cohere 2 +P'):(-4,-20,'right'),('real',2,'Whisper +P'):(4,-20,'center'),('real',2,'TinyASR +P'):(14,3,'left'),('real',2,'Nano (5분 조각) +P'):(-4,10,'right'),('real',2,'Soniox +P'):(0,11,'center'),('real',2,'Gemini +P'):(8,8,'left'),('real',2,'Daglo +P'):(0,-22,'center'),('real',0,'Soniox'):(0,-22,'center'),('real',0,'Gemini'):(6,9,'left'),('real',0,'Daglo'):(0,-22,'center'),('real',0,'Apple Speech'):(-2,-22,'center'),('real',0,'Nano (5분 조각)'):(-12,10,'right'),('real',0,'TinyASR'):(6,11,'left'),('real',0,'Cohere 2'):(0,-22,'center'),('real',0,'Whisper'):(-10,11,'center'),('full',0,'Cohere 2'):(4,-20,'left'),('full',0,'Cohere 2 Nano'):(-14,-20,'right'),('full',0,'Soniox'):(18,-20,'left'),('full',0,'Apple Speech'):(28,-4,'left'),('full',0,'Whisper'):(0,11,'center'),
('full',2,'Cohere 2 +N'):(2,-22,'left'),('full',2,'Cohere 2 Nano +N'):(-10,-22,'right'),('full',2,'Soniox +N'):(11,-4,'left'),('full',2,'Apple Speech +N'):(-26,8,'right'),('full',2,'Whisper +N'):(0,12,'center'),('full',2,'TinyASR +N'):(28,-4,'left'),('full',2,'Daglo'):(0,12,'center'),('full',2,'Daglo +N'):(0,-22,'center'),
('en',2,'Cohere 2 +N'):(-8,-22,'right'),('en',2,'Soniox +N'):(0,12,'center'),('en',2,'Gemini +N'):(11,4,'left'),('en',2,'Gemini'):(0,-22,'center'),('en',2,'Daglo'):(0,12,'center'),('en',2,'Daglo +N'):(0,-22,'center'),
('en',1,'Gemini'):(0,-24,'center'),('en',1,'Daglo'):(10,8,'left')}
titles=['전사만','화자 분리만','전사 + 화자 분리']
yl={'en':['단어 오류율 (%)','화자가 틀린 단어 (%)','화자 포함 단어 오류율 (%)'],'ko':['글자 오류율 (%)','화자가 틀린 단어 (%)','화자 포함 글자 오류율 (%)']};yl['full']=yl['en'];yl['real']=yl['ko']
rn={'real':'실제 한국어 회의, 2시간 8분, 33명 (국회 국토교통위 2026-11-12)','en':'영어 회의 4건, 7분씩','full':'영어 회의 1건 전체, 36분 (Gemini 미측정)','ko':'낭독을 이어 붙인 한국어 음성 3건, 4-8분 (로컬 전사 미측정)'}
for i,k in enumerate(('real','en','full','ko')):
    for j in range(3):
        a=ax[i][j];p=rows[k][j];a.set_xscale('log');a.set_xlim(.8,4500)
        top=max(q[4] for q in p)*1.18;lo_y={('real',0):8,('real',2):10}.get((k,j),0);top={('real',0):16,('real',2):21}.get((k,j),top);a.set_ylim(lo_y,top)
        f=front(p);xs=[];ys=[]
        for n,q in enumerate(f):
            if n:xs.append(q[1]);ys.append(ys[-1])
            xs.append(q[1]);ys.append(q[4])
        xs=[xs[0]]+xs+[4500];ys=[top]+ys+[ys[-1]]
        a.plot(xs,ys,color='#666666',lw=1.4,ls='--',zorder=1)
        placed=[]
        for q in sorted(p,key=lambda q:-q[4]):
            n,x,lo,hi,y,kind=q
            if kind!='api':a.plot([lo,hi],[y,y],color=COL[kind],lw=2,alpha=.55,zorder=2)
            a.scatter([x],[y],s=85,marker=MK[kind],color=COL[kind],edgecolor='white',linewidth=1.5,zorder=3)
        fig.canvas.draw()
        inv=a.transData;pts=[inv.transform((q[1],q[4])) for q in p]
        for q in sorted(p,key=lambda q:-q[4]):
            px,py=inv.transform((q[1],q[4]));best=None
            fixed=MAN.get((k,j,q[0]))
            if fixed:
                a.annotate(f'{q[0]}  {q[4]:.1f}',(q[1],q[4]),xytext=fixed[:2],textcoords='offset points',ha=fixed[2],fontsize=10.5,color='#191919',fontweight='bold' if q in f else 'normal')
                continue
            for dx,dy,ha in ((9,5,'left'),(-9,5,'right'),(9,-15,'left'),(-9,-15,'right'),(0,12,'center'),(0,-22,'center'),(9,18,'left'),(-9,18,'right'),(9,-28,'left'),(-9,-28,'right'),(9,31,'left'),(-9,31,'right')):
                t=a.annotate(f'{q[0]}  {q[4]:.1f}',(q[1],q[4]),xytext=(dx,dy),textcoords='offset points',ha=ha,fontsize=10.5,color='#191919',fontweight='bold' if q in f else 'normal')
                b=t.get_window_extent(fig.canvas.get_renderer());A=a.get_window_extent()
                hit=sum(b.overlaps(o) for o in placed)*3+sum(b.x0-5<u<b.x1+5 and b.y0-5<v<b.y1+5 for u,v in pts)*2+(b.x0<A.x0 or b.x1>A.x1 or b.y0<A.y0 or b.y1>A.y1)*4
                if best is None or hit<best[0]:
                    if best:best[1].remove()
                    best=(hit,t,b)
                else:t.remove()
                if hit==0:break
            placed.append(best[2])

        a.set_ylabel(yl[k][j],color='#666666',fontsize=11);a.grid(True,color='#ececec',lw=.8);a.set_axisbelow(True)
        for s in ('top','right'):a.spines[s].set_visible(False)
        for s in ('left','bottom'):a.spines[s].set_color('#bbbbbb')
        a.set_xticks([1,10,100,1000]);a.set_xticklabels(['1원','10원','100원','1,000원']);a.minorticks_off();a.tick_params(colors='#666666')
        if i==0:a.set_title(titles[j],fontsize=16,fontweight='bold',color='#191919',pad=34)
        if j==0:a.text(0,1.03,rn[k],transform=a.transAxes,fontsize=12.5,color='#191919',fontweight='bold')
        if k=='real' and j in (0,2):a.text(.98,.95,f'세로축은 {lo_y}%부터',transform=a.transAxes,fontsize=10.5,color='#666666',ha='right')
        if k=='real' and j==2:a.text(.02,.04,'그래프 밖: Soniox 단독 117%, Nemotron 3를 붙인 조합 모두 110-117%',transform=a.transAxes,fontsize=10.5,color='#666666')
        if i==3:a.set_xlabel('녹음 1시간당 비용 (로그 눈금)',color='#666666',fontsize=11)
fig.suptitle('녹음 1시간당 비용과 오류율: 왼쪽 아래일수록 좋음',fontsize=20,fontweight='bold',x=.06,ha='left',y=.988,color='#191919')
h=[plt.Line2D([],[],marker=MK[c],color='none',markerfacecolor=COL[c],markersize=10,label=l) for c,l in (('api','API 단독'),('mix','API 전사 + 로컬 화자 분리'),('local','로컬'))]+[plt.Line2D([],[],color='#666666',ls='--',label='Pareto 경계 (굵은 이름이 경계 위)   ·   +N: Nemotron 3, +P: pyannote (로컬 화자 분리)')]
fig.legend(handles=h,loc='upper left',bbox_to_anchor=(.055,.973),ncol=4,frameon=False,fontsize=12)
fig.text(.06,.012,'로컬 비용 = 맥 클라우드 임대료(시간당 $1, 가로 막대는 $0.57-$1.97) ÷ 처리 속도. 꽉 채워 쓴다고 본 값이며 작업을 비우고 되돌리는 비용과 최소 이용 시간은 뺌.\n'
 'API는 공시 단가($1 = 1,333원). 화자 분리만 따로 파는 API가 없어 전체 요금을 적용. 로컬 화자 분리의 오류는 여러 전사 결과에 붙여 잰 평균(실제 회의는 8종). 조건당 1회 측정.\n'
 '실제 회의의 정답은 국회 자막과 회의록(말을 다듬은 글)이라 오류율이 전체적으로 높게 나옴. Nano는 한 번에 넣으면 실패해 5분 조각으로 전사.\n'
 'OpenAI는 gpt-transcribe(측정 당시 scr의 기본 모델)를 scr처럼 30초씩 잘라 보낸 결과. 화자와 단어 시각을 주지 않아 전사만 비교.',fontsize=11,color='#666666',va='bottom',linespacing=1.6)
fig.subplots_adjust(left=.06,right=.985,top=.915,bottom=.098,hspace=.24,wspace=.17)
fig.savefig(sys.argv[2],dpi=110)
