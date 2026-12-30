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
    assert [expression_count(n) for n in (0,1,2,5,10,100)] == [0,39,63,92,99,100]
    assert mean_similarity_brightness({'a':.2,'b':.8})==50
    assert mean_similarity_brightness({})==0
    assert mean_similarity_brightness({'a':1.0})==100
