"""
docgen.py - store.yaml থেকে বটের ৫টা ডকুমেন্ট (docs/ ফোল্ডারে) বানায়।
এভাবে দাম/পলিসি এক জায়গায় (store.yaml) বদলালেই বটের জ্ঞানও বদলে যায়।

চালানো:   python docgen.py            (docs/ ফোল্ডারে লেখে)
          python docgen.py ফোল্ডার-নাম  (অন্য ফোল্ডারে লেখে, টেস্টের জন্য)
সাবধান: চালালে docs/ ফোল্ডারের আগের "01-...txt" ধরনের ফাইল মুছে নতুন করে বানায়।
(আপনার নিজে আপলোড করা অন্য নামের ফাইল মুছবে না।)
"""
import re
import sys
from pathlib import Path

from config import STORE, BRAND, SYMBOL

P = STORE["policy"]
NAME = BRAND.upper()
EMAIL = STORE["brand"]["support_email"]


def short(x):   # 75 -> $75, 4.99 -> $4.99
    return f"{SYMBOL}{x:g}"


def price(x):   # 18 -> $18.00
    return f"{SYMBOL}{x:.2f}"


def notice(kind):
    return f"DEMO STORE NOTICE: {NAME} and all {kind} in this document are fictional and are provided for demonstration purposes only."


def demo_note(what):
    return ["IMPORTANT DEMO NOTE", what]


def build_return():
    n = P
    return [
        f"{NAME} | RETURN & REFUND POLICY", notice("policies"), "",
        "1. RETURN WINDOW",
        f"Most items may be returned within {n['return_days']} days of the delivery date.", "",
        "2. RETURN CONDITION",
        f"Returned items must be {n['return_condition']}. {n.get('return_extra', '')}".strip(), "",
        "3. ITEMS THAT CANNOT BE RETURNED",
        "The following items are not eligible for return:",
        '- Products marked "Final Sale" on the product page',
        *[f"- {x}" for x in n["non_returnable"]],
        f"- Items returned more than {n['return_days']} days after delivery", "",
        "4. HOW TO START A RETURN",
        "1) Visit the Returns page on our website and enter your order number and email address.",
        "2) Select the item(s) you want to return and choose a return reason.",
        "3) Print the prepaid return label or show the provided QR code at a drop-off location.",
        "4) Pack the item(s) and drop off the parcel with the carrier shown on the label.", "",
        "5. RETURN SHIPPING",
        "- Returns shipped from within the United States are free.",
        "- For international orders, the customer is responsible for return shipping costs.", "",
        "6. REFUNDS",
        "After we receive and inspect your return, we will send you an email update. "
        f"Approved refunds are issued to the original payment method within {n['refund_days']} business days after the parcel is received. "
        f"Your bank may need an additional {n['bank_days']} business days to display the funds.",
        "Original shipping charges are not refunded unless the item arrived damaged or we sent the wrong item.", "",
        "7. EXCHANGES",
        "You may exchange an eligible item for a different size, color, or option at no extra cost, subject to stock availability. "
        "If the requested replacement is unavailable, we will issue a refund instead.", "",
        "8. DAMAGED, DEFECTIVE, OR INCORRECT ITEMS",
        f"If an item arrives damaged, defective, or different from what you ordered, email {EMAIL} within {n['damaged_report_days']} days of delivery. "
        "Include your order number and a photo of the issue. We will arrange a replacement or a full refund, including shipping, at no cost to you.", "",
        "9. LATE OR MISSING REFUNDS",
        f"If you have not received your refund {n['late_refund_days']} business days after the refund was issued, contact {EMAIL} and include your order number.", "",
        *demo_note("This is fictional sample policy content. The email address and website actions are placeholders for the demo store."),
    ]


def build_shipping():
    n = P
    return [
        f"{NAME} | SHIPPING POLICY", notice("shipping details"), "",
        "1. ORDER PROCESSING",
        f"Orders are normally processed within {n['processing_days']} business days.",
        f"Orders placed before {n['cutoff']} on a business day may ship the same business day or the next business day. "
        "Orders placed on weekends or holidays are processed on the next business day.", "",
        "2. SHIPPING WITHIN THE UNITED STATES",
        "Standard Shipping",
        f"- Estimated transit time: {n['std_days']} business days",
        f"- Cost: {short(n['std_cost'])}",
        f"- Free standard shipping on orders over {short(n['free_over'])}", "",
        "Express Shipping",
        f"- Estimated transit time: {n['exp_days']} business days",
        f"- Cost: {short(n['exp_cost'])}",
        "- Express shipping is not available for PO boxes.", "",
        "3. INTERNATIONAL SHIPPING",
        f"We ship to {n['intl_countries']}.",
        f"- Estimated transit time: {n['intl_days']} business days",
        f"- Shipping cost starts at {short(n['intl_from'])} and is calculated at checkout based on package weight and destination.",
        "Customers are responsible for customs duties and import taxes charged by their country.", "",
        "4. TRACKING AN ORDER",
        "We send a tracking email within 24 hours after an order ships. Use the tracking link in that email, "
        "or visit the Track Order page on our website and enter your order number and email address.", "",
        "5. SHIPPING DELAYS",
        "Delivery times are estimates and may be affected by holidays, sales events, or bad weather. "
        f"If your parcel has not arrived within {n['delay_grace_days']} business days after the estimated delivery date, contact {EMAIL}.", "",
        "6. INCORRECT SHIPPING ADDRESS",
        "Please review your shipping address carefully before placing an order.",
        f"If you notice an address error, contact us within {n['address_hours']} hour of placing the order. We cannot change the address after the order has shipped.",
        "If a parcel is returned to us because the address was incorrect, it can be shipped again after the customer pays the shipping cost.", "",
        "7. PARCEL MARKED AS DELIVERED BUT NOT RECEIVED",
        f"First, check with neighbors and other household members. If you still cannot locate the parcel, contact us within {n['not_received_days']} days of the delivery scan. "
        "We will open an investigation with the carrier.", "",
        *demo_note(f"All prices, delivery estimates, destinations, email addresses, and website actions above are fictional sample information for the {NAME} demo store."),
    ]


def build_guide():
    g = STORE["guide"]
    out = [f"{NAME} | {g['title']}", notice("information"), *g.get("intro", []), ""]
    for s in g["sections"]:
        out += [s["heading"], *s["lines"], ""]
    if g.get("help"):
        out += [g["help_heading"] if g.get("help_heading") else "HELP", g["help"], ""]
    out += demo_note("Recommendations in this document are fictional sample information and should not be treated as real brand guidance.")
    return out


def build_catalog():
    out = [f"{NAME} | PRODUCT CATALOG", notice("products, descriptions, prices, and availability details"),
           "All prices are in US dollars (USD).", ""]
    seen = []
    for p in STORE["products"]:
        if p["cat"] not in seen:
            seen.append(p["cat"])
    for cat in seen:
        out += [cat.upper(), ""]
        for p in STORE["products"]:
            if p["cat"] != cat:
                continue
            out += [f"{p['name']} ({p['sku']})", f"Price: {price(p['price'])}", *p.get("details", [])]
            if p.get("final_sale"):
                out.append(f"Final Sale: {p['final_sale']}. Final Sale items cannot be returned or exchanged.")
            out.append("")
    out += ["CURRENT FINAL SALE ITEMS"]
    fs = [p for p in STORE["products"] if p.get("final_sale")]
    out += [f"- {p['name']} ({p['sku']}): {p['final_sale']}." for p in fs] or ["- None right now."]
    out += ["Final Sale items cannot be returned or exchanged.", "",
            "CATALOG NOTES",
            "- Prices are listed in USD and do not include any shipping charges.",
            "- Shipping costs and delivery estimates are described in the Shipping Policy.",
            "- Return eligibility is described in the Return and Refund Policy.",
            f"- {STORE['guide']['title'].title()} information is described in the {STORE['guide']['title'].title()} document."]
    return out


def build_faq():
    n = P
    qa = lambda q, a: [f"Q: {q}", f"A: {a}", ""]
    out = [f"{NAME} | FREQUENTLY ASKED QUESTIONS (FAQ)", notice("information in this FAQ"), ""]
    out += ["ORDERS AND PAYMENT", ""]
    out += qa("Which payment methods do you accept?", f"We accept {n['payment_methods']}. We do not accept cash on delivery.")
    out += qa("Can I cancel or change my order?",
              f"You may request a cancellation or change within {n['address_hours']} hour of placing the order. Email {EMAIL} with your order number as soon as possible. "
              "After that, the order may have entered warehouse processing, so changes are not guaranteed. "
              "If the order has shipped, wait for delivery and follow the return process if the item is eligible.")
    out += qa("How do I know whether my order was placed successfully?",
              f"You should receive an order confirmation email within a few minutes. Check your spam folder if it is missing. If you still cannot find it, contact {EMAIL}.")
    out += qa("Do you have a physical store?", f"No. {NAME} is an online-only demo store.")
    out += ["DISCOUNTS", ""]
    out += qa("Is there a discount code for new customers?",
              f"New customers can use {n['discount_code']} for {n['discount_percent']}% off their first order. The code can be used once per customer, cannot be combined with other offers, and does not apply to Final Sale items.")
    out += qa("Can I use more than one discount code?", "No. Only one discount code can be used per order.")
    out += qa("Do you offer student or military discounts?", "No student or military discount is currently listed in this demo policy.")
    out += ["SHIPPING AND TRACKING", ""]
    out += qa("How long does shipping take?",
              f"Orders are processed within {n['processing_days']} business days. US Standard Shipping takes an estimated {n['std_days']} business days, "
              f"and Express Shipping takes {n['exp_days']} business days. International shipping takes an estimated {n['intl_days']} business days.")
    out += qa("How much does US shipping cost?",
              f"Standard Shipping costs {short(n['std_cost'])} and is free on orders over {short(n['free_over'])}. Express Shipping costs {short(n['exp_cost'])}. Express Shipping is not available for PO boxes.")
    out += qa("How can I track my order?",
              "We send a tracking email within 24 hours after the order ships. Use the link in that email, or visit the Track Order page and enter your order number and email address.")
    out += qa("Which countries do you ship to?",
              f"We ship to {n['intl_countries']}. International shipping starts at {short(n['intl_from'])}. Customers are responsible for any customs duties or import taxes charged by their country.")
    out += qa("Can I change my shipping address?",
              f"Contact us within {n['address_hours']} hour of placing the order if the address is incorrect. We cannot change the address after the order has shipped.")
    out += ["RETURNS AND EXCHANGES", ""]
    out += qa("What is the return window?",
              f"Most items may be returned within {n['return_days']} days of delivery if they are {n['return_condition']}.")
    out += qa("Are returns free?", "Returns shipped from within the United States are free. International customers pay return shipping.")
    out += qa("How long do refunds take?",
              f"After we receive and inspect the return, approved refunds are issued to the original payment method within {n['refund_days']} business days. "
              f"Your bank may need an additional {n['bank_days']} business days to display the funds.")
    out += qa("Can I exchange an item?",
              "Yes. Eligible exchanges are free and depend on stock availability. If the requested item is unavailable, we will issue a refund instead.")
    out += qa("Which items are not returnable?",
              f"Final Sale products, {n['non_returnable_short']} cannot be returned. Items returned more than {n['return_days']} days after delivery are also ineligible.")
    out += qa("What if my order arrives damaged, defective, or incorrect?",
              f"Email {EMAIL} within {n['damaged_report_days']} days of delivery. Include your order number and a photo. We will arrange a replacement or a full refund, including shipping, at no cost.")
    cats = []
    for f in STORE.get("extra_faq", []):
        if f["category"] not in cats:
            cats.append(f["category"])
    for c in cats:
        out += [c.upper(), ""]
        for f in STORE["extra_faq"]:
            if f["category"] == c:
                out += qa(f["q"], f["a"])
    out += ["CONTACT", ""]
    out += qa("How can I contact customer support?",
              f"Email {EMAIL}. Demo support hours are {n['support_hours']}. The team aims to reply within {n['reply_hours']} hours on business days.")
    out += qa("Do you offer phone support?", "No. Email is the only support channel listed for this demo store.")
    out += demo_note(f"{NAME} is a fictional demo brand. Product information, prices, discount codes, policies, contact details, and website features are sample data, not real commercial offers.")
    return out


def main(outdir="docs"):
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.iterdir():   # আগের (অন্য দোকানের) জেনারেট করা ফাইল সরানো
        if old.is_file() and re.match(r"^0\d-.*\.txt$", old.name):
            old.unlink()
    guide_file = STORE["guide"].get("file", "03-size-guide.txt")
    files = {
        "01-return-refund-policy.txt": build_return(),
        "02-shipping-policy.txt": build_shipping(),
        guide_file: build_guide(),
        "04-product-catalog.txt": build_catalog(),
        "05-faq.txt": build_faq(),
    }
    for name, lines in files.items():
        (out / name).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        print(f"  লেখা হলো: {out / name}")
    print(f"শেষ। দোকান: {BRAND}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "docs")
