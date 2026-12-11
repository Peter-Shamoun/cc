from claimclarity_lake.reference_codes import CATEGORY_OF_CARC, NEXT_STEP_OF_DENIAL_CATEGORY


def test_every_denial_category_has_a_next_step():
    assert set(CATEGORY_OF_CARC.values()) <= set(NEXT_STEP_OF_DENIAL_CATEGORY)
