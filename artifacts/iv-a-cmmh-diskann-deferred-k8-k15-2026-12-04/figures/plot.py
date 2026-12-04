"""Generate the IV-A DiskANN W4/L300 figures from the combined CSV."""
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

LABELS = ('Beam', 'Original\nσ=0.3', 'Original\nσ=1', 'Deferred\nk=1', 'Deferred\nk=8', 'Deferred\nk=15')
COLORS = ('#536679', '#b16b33', '#b16b33', '#27736b', '#27736b', '#27736b')


def plots(root):
    with (root/'iv-a-diskann-w4-l300-combined.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    specs = (
        ('graph_payload_kib_per_query','Graph payload (KiB/query)','graph-payload',1),
        ('nand_reads_per_query','NAND reads/query','nand-reads',3),
        ('recall_percent','Recall@10 (%)','recall',3),
    )
    for key,label,name,precision in specs:
        fig,ax=plt.subplots(figsize=(8.2,3.75),layout='constrained')
        values = [float(r[key]) for r in rows]
        if name=='graph-payload':
            ax.bar(range(6),values,color=COLORS,width=.68)
            ax.set_ylim(0,max(values)*1.18)
        else:
            ax.scatter(range(6),values,c=COLORS,s=62,zorder=3)
            spread=max(values)-min(values)
            ax.set_ylim(min(values)-spread*.19,max(values)+spread*.31)
        for i,value in enumerate(values):
            ax.annotate(f'{value:.{precision}f}',(i,value),xytext=(0,5),textcoords='offset points',ha='center',fontsize=8.5)
        ax.set_xticks(range(6),LABELS)
        ax.set_ylabel(label)
        ax.set_axisbelow(True)
        ax.grid(axis='y',alpha=.25)
        fig.savefig(root/'figures'/f'{name}.pdf')
        plt.close(fig)
    fig,(counts,ratios)=plt.subplots(1,2,figsize=(8.8,3.8),layout='constrained',gridspec_kw={'width_ratios':[1.3,1]})
    ks = ['1','8','15']
    deferred=rows[3:]
    expanded=[float(r['deferred_expanded_count']) for r in deferred]
    left=[float(r['deferred_not_expanded_count']) for r in deferred]
    percentages=[float(r['deferred_expansion_ratio_percent']) for r in deferred]
    counts.bar(ks, expanded, color='#27736b', label='Expanded')
    counts.bar(ks, left, bottom=expanded, color='#84afa9', label='Not expanded')
    counts.set_ylabel('Inserted candidates/query')
    counts.set_xlabel('Deferred k')
    counts.legend(frameon=False)
    ratios.bar(ks,percentages,color='#27736b')
    ratios.set_ylabel('Expanded / inserted (%)')
    ratios.set_xlabel('Deferred k')
    ratios.set_ylim(0,max(percentages)*1.2)
    for i,value in enumerate(percentages):
        ratios.annotate(f'{value:.2f}',(i,value),xytext=(0,4),textcoords='offset points',ha='center')
    for ax in (counts,ratios):
        ax.set_axisbelow(True)
        ax.grid(axis='y',alpha=.25)
    fig.savefig(root/'figures/deferred-candidates.pdf')
    plt.close(fig)


if __name__=='__main__':
    plots(Path(__file__).resolve().parent.parent)
