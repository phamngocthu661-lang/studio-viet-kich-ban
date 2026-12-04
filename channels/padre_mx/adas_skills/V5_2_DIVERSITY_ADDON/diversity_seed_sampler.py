#!/usr/bin/env python3
# coding: utf-8
"""PADRE MX V5.2: controlled design-seed selection (NOT story generation/audit).

Examples:
  python diversity_seed_sampler.py --count 50 --seed 20261204 --output seeds.jsonl
  python diversity_seed_sampler.py --count 50 --seed 20261204 --portfolio approved_outlines.jsonl

Portfolio rows may contain {"diversity_profile": {axis_id: option_code}}.
Missing or incomplete portfolio coverage MUST never be interpreted as a global originality PASS.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import hashlib, json, random

HERE=Path(__file__).resolve().parent
CFG=json.loads((HERE/'DIVERSITY_AXES_80.json').read_text(encoding='utf-8'))
AX={a['id']:a for a in CFG['axes']}
# These branch associations filter the proposed design seed. They are not legal validation.
BRANCH_ALLOWED={
'A': {'betrayal_mechanism':[1,3,4,7,10,14,15], 'asset_type':[1,3,4,6,8,14], 'legal_power_basis':[1,2,6,10,11], 'father_decision':[1,8,9,11,12,14], 'payoff_type':[2,4,5,7,8,12,13]},
'B': {'betrayal_mechanism':[1,3,4,7,10,14], 'asset_type':[1,2,4,6,8], 'legal_power_basis':[1,2,6,9,11,12], 'father_decision':[2,4,8,9,11,12], 'payoff_type':[2,4,6,7,8,13]},
'C': {'betrayal_mechanism':[1,2,6,8,9,11,12,16], 'asset_type':[4,5,7,8,11,12], 'legal_power_basis':[2,3,5,8,11], 'father_decision':[2,3,7,8,9,13], 'payoff_type':[1,4,10,11,12]},
'D': {'betrayal_mechanism':[1,5,7,9,13], 'asset_type':[3,4,9,10,13], 'legal_power_basis':[2,4,7,11,12], 'father_decision':[4,5,7,9,10,13], 'payoff_type':[3,5,8,9,12]},
'E': {'betrayal_mechanism':[1,7,8,10], 'asset_type':[1,2,7,11,12,13], 'legal_power_basis':[2,3,4,8,10], 'father_decision':[2,3,4,7,12,13], 'payoff_type':[7,8,10,11,12,13]},
'F': {'betrayal_mechanism':[2,3,6,7,11,12,14], 'asset_type':[1,3,7,9,11,12], 'legal_power_basis':[2,4,5,7,8,9], 'father_decision':[2,5,8,9,10,13], 'payoff_type':[3,4,5,7,9,12]},
}
# map 1-based indices, do not trust these filters as a substitute for causal/contractual review.

def norm_profile(p):
    return {k:v for k,v in (p or {}).items() if isinstance(k,str) and isinstance(v,str)}

def read_portfolio(path):
    if not path: return [],'NO_PORTFOLIO_PROVIDED'
    rows=[]
    with open(path,encoding='utf-8-sig') as f:
        for n,line in enumerate(f,1):
            if not line.strip(): continue
            try: o=json.loads(line)
            except Exception as e: raise ValueError(f'portfolio line {n}: invalid JSON: {e}')
            if not isinstance(o,dict): raise ValueError(f'portfolio line {n}: expected object')
            rows.append(o)
    completeness=sum(bool(norm_profile(r.get('diversity_profile') or r.get('story_dna'))) for r in rows)
    state=f'PARTIAL_DNA_COVERAGE_{completeness}_OF_{len(rows)}' if completeness!=len(rows) else 'DECLARED_DNA_ROWS_AVAILABLE_NO_CORPUS_COMPLETENESS_PROOF'
    return rows,state

def pick_weighted(rng, a, counts, branch=None):
    choices=a['options']
    idx=BRANCH_ALLOWED.get(branch,{}).get(a['id'])
    if idx: choices=[choices[i-1] for i in idx]
    # Rarity bias promotes underused codes but preserves moderate exploration.
    weights=[(1+counts[a['id']][opt['code']])**(-0.65) for opt in choices]
    return rng.choices(choices, weights=weights, k=1)[0]

def core_signature(branch, p):
    keys=['betrayal_mechanism','father_decision','payoff_type']
    return '|'.join([branch]+[p[k] for k in keys])

def weighted_novelty_penalty(p, counts):
    high=['betrayal_mechanism','father_decision','payoff_type','antagonist_motive','legal_power_basis','narrative_mode','revelation_order']
    return sum(counts[k][p[k]] for k in high)/len(high)

def allocate_branches(count, override=None):
    if override: return [override]*count
    ratios=CFG['target_branch_ratios']; floors={k:int(count*r) for k,r in ratios.items()}; remaining=count-sum(floors.values())
    order=sorted(ratios, key=lambda k:(count*ratios[k]-floors[k],-list(ratios).index(k)),reverse=True)
    for k in order[:remaining]: floors[k]+=1
    ret=[]
    for k in ratios: ret.extend([k]*floors[k])
    return ret

def main():
    ap=argparse.ArgumentParser(description='Create diverse design seeds ONLY, not audited story briefs or scripts.')
    ap.add_argument('--count',type=int,default=50)
    ap.add_argument('--seed',type=int,default=20261204)
    ap.add_argument('--branch',choices=list('ABCDEF'))
    ap.add_argument('--portfolio',type=Path)
    ap.add_argument('--output',type=Path,default=Path('PADRE_MX_V5_2_DESIGN_SEEDS.jsonl'))
    args=ap.parse_args()
    if args.count <1 or args.count>500: ap.error('--count must be between 1 and 500. For 10,000 scripts, run sequential batches and expand substantive canonical taxonomy whenever core combinations saturate; never weaken duplicate gates.')
    rng=random.Random(args.seed)
    rows,coverage=read_portfolio(args.portfolio)
    counts=defaultdict(Counter)
    existing_core=set(); existing_profiles=set()
    for r in rows:
        profile=norm_profile(r.get('diversity_profile') or r.get('story_dna'))
        for k,v in profile.items():
            if k in AX: counts[k][v]+=1
        branch=r.get('branch') or r.get('primary_branch') or profile.get('primary_branch')
        if branch in list('ABCDEF') and all(k in profile for k in ['betrayal_mechanism','father_decision','payoff_type']): existing_core.add(core_signature(branch,profile))
        if profile: existing_profiles.add(hashlib.sha256(json.dumps(profile,sort_keys=True,ensure_ascii=False).encode()).hexdigest())
    branches=allocate_branches(args.count,args.branch);rng.shuffle(branches)
    output=[];seen_core=set(existing_core);skipped=0
    for j,br in enumerate(branches):
        pool=[]
        for attempt in range(250):
            p={'primary_branch':br}
            # Select a purposeful *subset* of 80 axes. Randomizing all 80 independently
            # would create contradictory constraints; this is a design seed, not a story.
            required=['relationship_configuration','antagonist_motive','father_imperfection',
                      'father_reason_endure','betrayal_mechanism','asset_type',
                      'legal_power_basis','evidence_origin','father_decision',
                      'antagonist_countermove','payoff_type','ending_cost',
                      'narrative_mode','hook_pattern','revelation_order',
                      'professional_world','setting_state']
            selected=set(required)
            for group,count in [('NARRATIVE_ARCHITECTURE',1),('WORLD_AND_CONTEXT',2),
                                ('SCENE_EXECUTION',2),('RELATIONAL_COMPLEXITY',2),
                                ('RHYTHM_AND_PART_BALANCE',1)]:
                candidates=[a['id'] for a in CFG['axes'] if a['group']==group and a['id'] not in selected]
                selected.update(rng.sample(candidates,k=min(count,len(candidates))))
            for axis in sorted(selected):
                o=pick_weighted(rng,AX[axis],counts,br)
                p[axis]=o['code']
            core=core_signature(br,p)
            full=hashlib.sha256(json.dumps(p,sort_keys=True).encode()).hexdigest()
            if core in seen_core or full in existing_profiles:
                skipped+=1;continue
            penalty=weighted_novelty_penalty(p,counts)
            pool.append((penalty,rng.random(),p,core,full))
            if len(pool)>=6:break
        if not pool:raise RuntimeError(f'No unused core key available for sample {j+1}; increase taxonomy and re-evaluate causal compatibility rather than weakening gate.')
        _,_,p,core,full=min(pool)
        seen_core.add(core);existing_profiles.add(full)
        for k,v in p.items():
            if k in AX: counts[k][v]+=1
        labels={k:next((o['label_vi'] for o in AX[k]['options'] if o['code']==v),v) for k,v in p.items() if k in AX}
        labels['primary_branch']=br
        output.append({'design_seed_id':f'V52-SEED-{j+1:05d}', 'seed':args.seed, 'status':'SEED_ONLY_NOT_AUDITED', 'primary_branch':br,'diversity_profile':p,'selected_options_vi':labels, 'core_signature_sha256':hashlib.sha256(core.encode()).hexdigest(), 'requirements':['Generate an actual original causal premise using this inspiration seed','Validate owner/power/legal basis, timeline and narrator knowledge','Reject incompatible combination; never force the sample','Run V5.1 top-neighbor, hard triple, beat alignment and human semantic audit','Do not send to Writer without editor approval']})
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('w',encoding='utf-8') as f:
        for row in output:f.write(json.dumps(row,ensure_ascii=False)+'\n')
    rep={'seed':args.seed,'design_seed_count':len(output),'branch_distribution':dict(Counter(x['primary_branch'] for x in output)),'axis_count_available':len(AX),'selected_axes_per_seed':len(output[0]['diversity_profile']) if output else 0,'portfolio_row_count':len(rows),'portfolio_coverage':coverage,'exact_core_collisions_in_output':0,'candidate_retries_due_to_existing_core_or_exact_profile':skipped,'true_originality_verified':False,'pass_ready_for_writer':False,'warning':'Seed variety is NOT plot novelty. Validate causal logic, evidence, law, semantic similarity, editor approval.'}
    rpt=args.output.with_suffix('.report.json');rpt.write_text(json.dumps(rep,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'output':str(args.output),'report':str(rpt),**rep},ensure_ascii=False))

if __name__=='__main__': main()
