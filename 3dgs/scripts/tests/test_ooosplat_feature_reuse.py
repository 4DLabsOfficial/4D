from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).parents[1]))
from ooosplat_feature_reuse import LRU


def test_reuses_identical_object_and_never_exceeds_budget():
    reads=[]
    def load(name):
        reads.append(name)
        return {"original":name},4
    cache=LRU(8,load)
    a=cache.get('a');b=cache.get('b')
    assert cache.get('a') is a
    cache.get('c')
    assert list(cache.values)==['a','c'] and cache.bytes==8
    assert cache.get('a') is a and reads==['a','b','c']
    cache.get('b')
    assert reads==['a','b','c','b'] and cache.bytes<=8


def test_oversize_features_are_loaded_without_unbounded_retention():
    cache=LRU(3,lambda name:(name,4))
    assert cache.get('a')=='a'
    assert cache.bytes==0 and not cache.values
