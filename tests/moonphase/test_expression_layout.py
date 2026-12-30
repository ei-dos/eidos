import numpy as np
from eidos.moonphase.expression_layout import (
    read_expression_layout, expression_count, mean_similarity_brightness, expression_attributes,
    POSITION_COUNT,MEANING_COUNT,
)

def test_exact_layout_capacity_and_independent_channels():
    layout=read_expression_layout()
    assert len(layout.meaning_indices)==POSITION_COUNT
    assert np.all(np.bincount(layout.meaning_indices//900,minlength=12)==90000)
    assert np.all(np.bincount(layout.meaning_indices//100,minlength=108)==10000)
    counts=np.zeros(MEANING_COUNT,dtype=np.uint8);brightness=counts.copy()
    counts[0]=100;brightness[0]=0
    counts[1]=39;brightness[1]=100
    attributes=expression_attributes(layout,counts,brightness)
    assert attributes[:,1].sum()==139
    assert np.count_nonzero(attributes[:,0])==39
    assert np.max(attributes[:,0])==100
    counts[:]=100;brightness[:]=100
    assert np.all(expression_attributes(layout,counts,brightness)==100*np.array([1,.01]))

def test_frequency_and_similarity_are_separate():
    assert [expression_count(n) for n in (0,1,2,5,10,100)] == [0,25,58,99,100,100]
    assert [expression_count(n) for n in range(7)] == [0,25,58,82,94,99,100]
    assert mean_similarity_brightness({'a':.2,'b':.8})==50
    assert mean_similarity_brightness({})==0
    assert mean_similarity_brightness({'a':1.0})==100

def test_activation_is_nested_and_ownership_preserved():
    layout=read_expression_layout()
    assert layout.version == "expression-layout:v0.9:urban-v3"
    n=np.zeros(MEANING_COUNT,dtype=np.uint8); n[0]=expression_count(1)
    b=np.full(MEANING_COUNT,87,dtype=np.uint8)
    first=expression_attributes(layout,n,b)
    n[0]=expression_count(2)
    second=expression_attributes(layout,n,b)
    assert first[:,1].sum()==25 and second[:,1].sum()==58
    assert np.all(second[first[:,1]>0,0]==87)
    assert np.all(layout.meaning_indices[second[:,1]>0]==0)
