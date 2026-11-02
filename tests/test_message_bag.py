from utils.message_bag import MessageBag

def test_every_message_used_before_repeat_and_no_back_to_back():
    bag = MessageBag(list("ABCDE"))
    seq = [bag.next() for _ in range(200)]
    for i in range(0, 200, 5):
        assert sorted(seq[i:i + 5]) == list("ABCDE")
    assert all(a != b for a, b in zip(seq, seq[1:]))

def test_single_and_empty():
    assert MessageBag(["x"]).next() == "x"
    assert MessageBag([]).next() is None
