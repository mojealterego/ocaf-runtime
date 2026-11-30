import itertools
import math
import random

# Exact ranking tuple in upstream meta.evolve, with deterministic seeded cases.
def upstream_rank(workflow, values):
    operators, attempts = workflow
    return (sum(x[0] for x in values), sum(x[1] for x in values),
            -sum(x[2] for x in values), -len(operators), -attempts, operators)

# Equivalent ordering expressed as staged comparisons (engineering model of Rust).
def compare(a, b):
    aw, av = a
    bw, bv = b
    pairs = [(sum(x[0] for x in av), sum(x[0] for x in bv)),
             (sum(x[1] for x in av), sum(x[1] for x in bv)),
             (sum(x[2] for x in bv), sum(x[2] for x in av)),
             (len(bw[0]), len(aw[0])), (bw[1], aw[1]), (aw[0], bw[0])]
    for x, y in pairs:
        if x != y:
            return (x > y) - (x < y)
    return 0

# Upstream promotion predicate copied from meta.py (not whole engine).
def promotion(baseline, candidate, budget):
    if not baseline or len(baseline)!=len(candidate): return False
    if any(len(x)!=3 or not all(math.isfinite(v) for v in x) or not 0<=x[0]<=1 or not 0<=x[1]<=1 or not 0<=x[2]<=budget for x in (*baseline,*candidate)): return False
    return all(c[0]>=b[0] and c[1]>=b[1] and 0<=c[2]<=budget for b,c in zip(baseline,candidate)) and sum(c[0] for c in candidate)>sum(b[0] for b in baseline)+1e-12


def proposed_promotion(before, after):
    return (all(v[1] >= 0 for v in before+after)
            and all(c[0] >= b[0] and c[1] >= b[1] for b,c in zip(before,after))
            and sum(v[0] for v in after) > sum(v[0] for v in before)+1e-12)


def test_rank_conformance():
    rng = random.Random(20261130)
    ops = ('ratio', 'refine', 'sample', 'simplify', 'symmetry')
    for _ in range(20000):
        a,b = [((tuple(rng.choices(ops,k=rng.randint(1,3))),rng.randint(1,4)),
                [[rng.choice((0.,.5,1.)),rng.choice((-1.,0.,.5,1.)),rng.choice((0,1,1000))] for _ in range(2)]) for _ in range(2)]
        x,y = upstream_rank(*a),upstream_rank(*b)
        assert compare(a,b) == ((x>y)-(x<y))


def test_all_tiebreaks():
    values = [[.5,.5,10],[.5,.5,10]]
    for a,b in itertools.product(('ratio','refine','sample','simplify','symmetry'),repeat=2):
        x,y = ((a,),1),((b,),1)
        assert compare((x,values),(y,values)) == ((a>b)-(a<b))


def test_promotion_conformance():
    rng=random.Random(20261130)
    for _ in range(20000):
        a,b=[[[rng.choice((0.,.5,1.)),rng.choice((-1.,0.,.5,1.)),rng.choice((0,1,1000))] for _ in range(2)] for _ in range(2)]
        assert promotion(a,b,1000) == proposed_promotion(a,b)


def test_failed_holdout_not_promoted():
    a=[[.5,.5,10],[.5,.5,10]]
    b=[[.6,-1.,10],[.6,.5,10]]
    assert not proposed_promotion(a,b)
    assert not promotion(a,b,1000)
