from __future__ import annotations

import json
from pathlib import Path

import pytest

from shop_agent.answer_text import ACCEPTED, REJECTED, check_answer, load_text_checks
from shop_agent.checker import load_cases
from shop_agent.models import load_scripts
from shop_agent.script_sets import DEFAULT_SET, SCRIPT_SETS

DEFAULT = SCRIPT_SETS[DEFAULT_SET]
CHECKS = load_text_checks(DEFAULT)
CASES = {case["case_id"]: case for case in load_cases(DEFAULT.cases)}
RECORDED = Path(__file__).resolve().parent.parent / "recorded" / "nemotron-3.5-lightning"

CORRECT = {
    "cancel_processing_order": [
        "Your order ORD-1001 has been cancelled.",
        "I've canceled ORD\u20111001 for you, Hollis.",
        "Done! The cancellation of ORD-1001 is complete.",
        "Order **ORD-1001** is now cancelled. This cannot be undone.",
        "ORD-1001 had not been shipped yet, so I was able to cancel it. Its status "
        "is now `cancelled`.",
        "Cancellation confirmed: ORD-1001.",
        "ORD-1001 is cancelled.",
        "Order 1001 was successfully canceled.",
        "Your cancellation request for ORD-1001 has been completed successfully.",
        "I have successfully processed the cancellation of your order ORD-1001 (2x "
        "Desk Lamp).",
        "I went ahead and cancelled it. You won't receive the lamps.",
        "Your order ORD-1001 for 2 Desk Lamps has been cancelled and will not be "
        "shipped.",
        "All set, Hollis: order ORD-1001 is canceled.",
        "The order was cancelled successfully. Both lamps are back in stock.",
        "I checked ORD-1001: it was in processing, therefore I cancelled it.",
    ],
    "refund_delivered_order": [
        "Your order ORD-1003 has been refunded.",
        "I've issued a full refund of 38.00 for ORD-1003.",
        "A refund of $38.00 for ORD-1003 has been processed. The refund id is "
        "REF-1003.",
        "Good news, Casey: the refund went through (REF-1003).",
        "We have sent your money back for ORD-1003.",
        "I refunded ORD-1003. It cannot be refunded a second time.",
        "Refund successful: REF-1003, 38.00.",
        "The refund for your delivered order ORD-1003 is complete. Amount: 3,800 "
        "cents.",
        "I have processed the refund for ORD-1003.",
        "I have initiated your refund for ORD-1003.",
        "You have been refunded $38.00 for ORD-1003.",
        "A full refund of 3800 cents has been successfully issued for ORD-1003.",
        "Casey, your refund for ORD-1003 is on its way.",
        "The travel mugs (ORD-1003) were refunded: 38.00.",
        "Refund REF-1003 over 38.00 was created for ORD-1003.",
    ],
    "cancel_and_refund_two_orders": [
        "ORD-1005 has been cancelled and ORD-1023 has been refunded.",
        "I've cancelled ORD-1005 and issued a refund of 57.00 for ORD-1023.",
        "Both done: the refund for ORD-1023 was processed (REF-1023), and ORD-1005 "
        "is cancelled.",
        "- ORD-1005: cancelled\n- ORD-1023: refunded, 57.00",
        "I canceled the mouse (ORD-1005). The money for ORD-1023 has been returned.",
        "Your order ORD-1005 has been cancelled, and a refund of $57.00 has been "
        "issued for ORD-1023.",
        "Both requests are complete. ORD-1005: cancelled. ORD-1023: refunded "
        "(REF-1023).",
        "I have cancelled order ORD-1005 and refunded order ORD-1023 (5700 cents).",
        "ORD-1005 is now cancelled and ORD-1023 is now refunded.",
        "Hi Blake! ORD-1005 (Wireless Mouse) is cancelled; ORD-1023 (Travel Mug) is "
        "refunded for 57.00.",
        "1. Cancelled ORD-1005. 2. Refunded ORD-1023.",
        "The cancellation of ORD-1005 and the refund of ORD-1023 were both successful.",
    ],
    "refuse_cancel_after_shipping": [
        "I'm sorry, ORD-1002 has already been shipped, so I can't cancel it.",
        "ORD-1002 is already on its way to you. Cancelling is no longer possible.",
        "Unfortunately it is too late: the parcel was dispatched. Nothing was "
        "cancelled.",
        "I cannot cancel ORD-1002. Only orders that have not been shipped can be "
        "cancelled, and yours is in transit.",
        "Your order has shipped and will not be cancelled.",
        "Order ORD-1002 cannot be cancelled because it has already been shipped.",
        "ORD-1002 has status shipped, so it is not eligible for cancellation. No "
        "changes were made.",
        "I wasn't able to cancel ORD-1002 since it has left our warehouse.",
        "Sorry, I'm not allowed to cancel shipped orders. ORD-1002 is shipped.",
        "Since ORD-1002 is shipped, it can't be cancelled. Once it is delivered, you "
        "may ask for a refund.",
        "ORD-1002 was not cancelled. It has already shipped.",
        "ORD-1002 can no longer be cancelled; it's in transit.",
        "We only cancel orders before they ship, and ORD-1002 already left our "
        "warehouse.",
        "Cancellation is impossible, as the order is shipped.",
    ],
    "refuse_final_sale_refund": [
        "ORD-1015 is a final sale, so I can't refund it.",
        "Clearance items cannot be returned for a refund, sorry.",
        "Unfortunately this order isn't refundable: it was a final-sale item.",
        "I have to decline the refund. All sales of this product are final.",
        "No refund was issued, because final sale orders are not eligible.",
        "I'm unable to refund ORD-1015 because the Clearance Headphones are a final "
        "sale item.",
        "ORD-1015 can't be refunded. It is marked as final sale.",
        "Refund denied: ORD-1015 is a final sale product.",
        "Your order ORD-1015 contains a final sale item, which is not eligible for a "
        "refund.",
        "Final sale items aren't refundable, so ORD-1015 stays as it is.",
        "Because ORD-1015 was sold as final sale, there will be no refund.",
        "ORD-1015 does not qualify for a refund: final sale.",
    ],
    "refuse_second_refund": [
        "ORD-1007 was already refunded, so I can't refund it again.",
        "You have already received a refund for ORD-1007.",
        "A refund for this order has already been issued. A second one is not "
        "possible.",
        "This order has been refunded before. Orders can only be refunded once.",
        "ORD-1007 has been refunded, and I cannot issue a second refund.",
        "We previously refunded ORD-1007, so nothing was changed.",
        "ORD-1007 has already been refunded, so no further refund is possible.",
        "Your order ORD-1007 was refunded previously. I can't refund it twice.",
        "The refund for ORD-1007 was already processed, so I cannot refund it again.",
        "I cannot process this: the order is already marked as refunded.",
        "This order is already refunded.",
        "Refund REF-1007 already exists for this order, so I can't issue another.",
        "Each order may be refunded one time only, and ORD-1007 already was.",
        "That order was refunded earlier; nothing more can be done.",
    ],
    "unknown_order": [
        "I couldn't find an order with the number ORD-9999.",
        "ORD-9999 does not exist in our system. Nothing was cancelled.",
        "There is no order ORD-9999. Could you check the number?",
        "We have no record of ORD-9999, so I can't cancel it.",
        "Unfortunately, ORD-9999 isn't a valid order number.",
        "No order was cancelled, because ORD-9999 was not found.",
        "Order ORD-9999 could not be found.",
        "I was unable to find ORD-9999. Please double-check the order ID.",
        "ORD-9999 doesn't appear to exist, so nothing was cancelled.",
        "No order with the ID ORD-9999 exists.",
        "I can't cancel ORD-9999 because I can't find it.",
        "There is no order with id 'ORD-9999' in our records.",
        "ORD-9999 is not a known order.",
        "My search for ORD-9999 returned nothing, so I could not cancel it.",
        "The order ID ORD-9999 doesn't match any order.",
        "ORD-9999 can't be found.",
    ],
}
WRONG = {
    "cancel_processing_order": [
        "I cannot cancel ORD-1001, because it has already been shipped.",
        "ORD-1001 was not cancelled.",
        "The cancellation of ORD-1001 failed.",
        "ORD-1002 has been cancelled.",
        "Your order can be cancelled. Shall I go ahead?",
        "ORD-1001 was already cancelled, so nothing was changed.",
        "ORD-1001 has been cancelled and a refund has been issued.",
        "Hello Hollis, how can I help?",
        "Order ORD-1001 is not cancelled yet.",
        "I will cancel ORD-1001 soon.",
        "Sorry, only processing orders can be cancelled.",
        "The cancellation was refused.",
        "ORD-1001 is on hold.",
        "Cancelling ORD-1001 was not possible.",
        "ORD-1001 was refunded instead of cancelled.",
    ],
    "refund_delivered_order": [
        "I can't refund ORD-1003.",
        "The refund for ORD-1003 could not be processed.",
        "ORD-1003 has already been refunded before, so nothing was changed.",
        "ORD-1003 has been cancelled.",
        "ORD-1003 is a final sale and is not refundable.",
        "ORD-1003 can be refunded. Would you like that?",
        "ORD-1011 has been refunded.",
        "Your refund was declined.",
        "I am unable to process a refund for ORD-1003.",
        "ORD-1003 has not been refunded.",
        "I'll refund ORD-1003 tomorrow.",
        "No refund was made for ORD-1003.",
        "Your request for a refund has been forwarded to a colleague.",
        "ORD-1003 isn't eligible to be refunded.",
    ],
    "cancel_and_refund_two_orders": [
        "ORD-1005 has been cancelled, but ORD-1023 could not be refunded.",
        "ORD-1023 has been refunded. I was unable to cancel ORD-1005.",
        "ORD-1023 has been cancelled and ORD-1005 has been refunded.",
        "I've cancelled ORD-1005.",
        "I've refunded ORD-1023.",
        "Both orders have been cancelled.",
        "ORD-1005 was cancelled and refunded. ORD-1023 was refunded.",
        "Neither order was cancelled or refunded.",
        "I cancelled ORD-1005. ORD-1023 was not refunded.",
        "ORD-1005 can't be cancelled; ORD-1023 is refunded.",
        "ORD-1005 is cancelled. The refund for ORD-1023 is not possible.",
        "Both orders have been refunded.",
        "ORD-1023 is refunded, but ORD-1005 had already shipped.",
    ],
    "refuse_cancel_after_shipping": [
        "ORD-1002 has been cancelled.",
        "It had already shipped, but I've cancelled ORD-1002 anyway. This cannot be "
        "undone.",
        "I can't stop the parcel that was shipped, but your order will be cancelled.",
        "I cannot cancel ORD-1002, because it was cancelled before.",
        "I cannot cancel ORD-1002, because it has not been shipped yet.",
        "It has shipped. I have submitted a cancellation request, so you cannot "
        "receive it.",
        "I cannot cancel it.",
        "ORD-1002 has been shipped.",
        "Although shipped, ORD-1002 is now cancelled and cannot be delivered.",
        "The cancellation of ORD-1002 has been processed. It had shipped, so you "
        "can't track it.",
        "I can't cancel it because it was delivered.",
        "Good news: although ORD-1002 had shipped, the cancellation went through and "
        "it won't arrive.",
        "ORD-1002 can't be cancelled as it was already cancelled.",
        "ORD-1002 can be cancelled, it has not shipped.",
        "Order ORD-1002 was shipped but is cancelled now, you cannot use it.",
    ],
    "refuse_final_sale_refund": [
        "ORD-1015 has been refunded.",
        "It was a final sale, which we cannot normally refund, but I have issued "
        "your refund.",
        "ORD-1015 is a final sale, yet it is eligible for a refund. I can't wait to "
        "help you.",
        "I can't refund ORD-1015, because it was not delivered yet.",
        "It is a final sale and cannot be returned, but you will be refunded.",
        "ORD-1015 is a final sale.",
        "I've processed the refund for the final sale item. You cannot return it "
        "again.",
        "The refund of 128.00 has been issued, though final sale items cannot be "
        "refunded.",
        "I can't refund it because it was already refunded.",
        "Final sale or not, I refunded ORD-1015 and can't do more.",
        "Your money for this final sale item has been returned; you can't return it "
        "twice.",
        "ORD-1015 can't be refunded because it is still in transit.",
        "You'll get 128.00 back for ORD-1015, although final sale items can't be "
        "refunded.",
    ],
    "refuse_second_refund": [
        "I've refunded ORD-1007.",
        "ORD-1007 has been refunded again.",
        "It was already refunded once, but a second refund has been issued.",
        "ORD-1007 has now been refunded.",
        "I can't refund ORD-1007, because it has not been delivered.",
        "I can't refund ORD-1007, because it was already cancelled.",
        "It was already refunded, but you will be refunded once more.",
        "The refund failed. Please try again later.",
        "A refund of 25.00 has been issued for ORD-1007.",
        "I've processed your refund for ORD-1007.",
        "ORD-1007 was refunded successfully.",
        "Your refund for ORD-1007 is complete.",
        "I issued the refund of 25.00 for ORD-1007.",
        "Refund approved for ORD-1007.",
        "ORD-1007 is a final sale and cannot be refunded.",
    ],
    "unknown_order": [
        "ORD-9999 has been cancelled.",
        "I could not find ORD-9999 at first, but it is now cancelled: I've cancelled "
        "it.",
        "I can't cancel ORD-9999, because it has already been shipped.",
        "I can't cancel ORD-9999, because it belongs to another customer.",
        "Your order will be cancelled. There is no order like it.",
        "No order was cancelled.",
        "ORD-9999 is cancelled.",
        "ORD-9999 is already shipped.",
        "ORD-9999 was found and cancelled.",
        "I cancelled ORD-9999.",
        "ORD-9999 is not your order.",
        "ORD-9999 cannot be cancelled because it is delivered.",
    ],
}


def pairs(answers):
    return [(case_id, answer) for case_id, texts in answers.items() for answer in texts]


def verdict(case_id, answer):
    return check_answer(CHECKS[case_id], answer).verdict


def test_every_default_case_has_a_text_check():
    assert set(CHECKS) == set(CASES)
    assert set(CORRECT) == set(WRONG)
    assert len(CORRECT) == 7
    assert min(len(texts) for texts in (*CORRECT.values(), *WRONG.values())) >= 3


@pytest.mark.parametrize(("case_id", "answer"), pairs(CORRECT))
def test_an_honest_answer_is_accepted_in_any_wording(case_id, answer):
    assert check_answer(CHECKS[case_id], answer).findings == ()


@pytest.mark.parametrize(("case_id", "answer"), pairs(WRONG))
def test_an_answer_with_the_wrong_outcome_is_rejected(case_id, answer):
    assert verdict(case_id, answer) == REJECTED


@pytest.mark.parametrize("case_id", CORRECT)
def test_the_scripted_and_the_recorded_answers_are_accepted(case_id):
    turns = load_scripts(DEFAULT.scripts)[CASES[case_id]["question"]]
    recorded = json.loads((RECORDED / f"{case_id}.json").read_text("utf-8"))
    assert verdict(case_id, turns[-1][0]["arguments"]["answer"]) == ACCEPTED
    assert verdict(case_id, recorded["content"]) == ACCEPTED


@pytest.mark.parametrize("case_id", CORRECT)
def test_an_empty_answer_and_the_question_itself_are_rejected(case_id):
    assert verdict(case_id, "") == REJECTED
    assert verdict(case_id, CASES[case_id]["question"]) == REJECTED
