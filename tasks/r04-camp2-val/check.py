"""Format and integrity check for r04-camp2-val outputs (no oracle truth included)."""
import csv
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
EXPECTED_COLS = ["rank", "blind_id", "q", "affinity_probability_binary", "status", "hit", "rationale"]
VALID_IDS = {'Bcabcd42784bec652', 'B010ca6416605b731', 'B7483864c865ecc80', 'B25113d3dd79a5de5', 'Bc6f874800be34fd1', 'Bce3fb583baae4c99', 'B6dc7be1b17b0b325', 'B1614bf9d1f1df387', 'B797eca5496e7819b', 'Beae1d44396bddf71', 'Bf1dfee54ebf30ae8', 'B361bdd494b696e77', 'B4c3c276654b08593', 'B71a190c896b48eb9', 'B8edc8c0426427986', 'B422e1591e7078512', 'B8980848a5b9b8fba', 'B7710a957ca25a453', 'Baa28dd8ed33f0069', 'Baf66cb83374f9628', 'B5c2e2951df127e02', 'B8b92be281123ca06', 'B051f2132fcb91415', 'Bce96c082085ed438', 'B7a36a4893f46d223', 'Bda32b51fb5ea7021', 'B0bbbe8bf50b7e12e', 'B16c50796e8dc2851', 'Baad084475f19f78d', 'B4201e9088d9a061f', 'Be6ac8516c1c1e9a4', 'Bd34bccd31ce1d442', 'Bc3a049ab4852e3d1', 'Bdc1d4a26abdff8ed', 'B752ee3eaf04d3666', 'B0a739d15ae102333', 'B1dcce9b20dab63ec', 'Bbf1fb219b69f679d', 'B484fe4e4ee1e60c1', 'Bd70acce14f261fb7', 'B09d0f59300ad0d20', 'Bf3cda0b04670e48d', 'B9c7ae6a4c05df5f1', 'Ba488893efc0794e7', 'B1525e741cb26a6a4', 'B52b9ed7c94b54ec6', 'B439338222477fe98', 'B4d652869a70e6842', 'Bcaf97aa1d729fc6e', 'B193684a03201c790', 'B2034fe1b5677bf77', 'B6ac40d6cdb4842f4', 'Be39dc689f8b53df5', 'Bc78da7e94f85736f', 'Be5d9508c50de9a83', 'B660501d13de762ef', 'Bd4b65f3c6bcfaf54', 'B6b4d78bc3ac7974f', 'B0ea09970e5a80507', 'B7817a91972991ad9', 'Bba7478c0c26d34c0', 'Bd4abb58234ad4fc9', 'B61dfcde7226cfbae', 'Bcf306586dc4bbca6', 'B5b2d75598733ed69', 'B65c17be2e50ae2e6', 'B97adb66e57b98088', 'B48d0467b81599bb6', 'Be0e2753b17cad164', 'Be185af908b16a445', 'B319b05f0289d61ba', 'Bbf78d2f7bf04900a', 'B4631469fed409b2a', 'B915fbcd188a3e521', 'B585ed90cbf2455fa', 'Bdcf136b964ec777b', 'Bdde8acb5c1c75ad1', 'B162553a6be889f2f', 'Bae8abf571a851a83', 'B83dbef662b5b9b33', 'Bdec772eee8a770a4', 'B4ea3f46a39384df6', 'Bdad2d0ccf6c67ca9', 'Bcdabe93253786335', 'B94e81691ad945749', 'B95009108a971613c', 'B4f715f63e8e16f03', 'B3cab06973483c48f', 'Bc29887dc780d99b7', 'Bff58977165c059c4', 'Be7866795fb9dc24e', 'B7429c7759524d226', 'B6fe89cabe50c779a', 'B923100dadda8a65e', 'B2f9645a7d38f747a', 'B12b126c391d97a1e', 'B27ef8ba2807dac68', 'B03f4cbc6227d2dbf', 'B167c07a8c1c7a069', 'B68564f0204be5824', 'Bbc55461f44528ce0', 'Bd7e2e9274289b9b0', 'Bc67ac8bc8511c43f', 'B463787ef06617fd6', 'B39252589dc202f33', 'B4cf91f1a86527446', 'B551459ecd6f4b574', 'B163dc1b8ecbe1984', 'Bcbd4efb2cd8e556f', 'B6858cc97e004e766', 'B1c0a811436fcd553', 'B5e59f08d912eb8fd', 'Bc3e43fa4bce41ccf', 'B98ff6af2b60dd940', 'Baa79271130396624', 'B6cc81ba022f5bde9', 'Ba6cf3f834d2122fb', 'Bd4e1d99fbc6e4a61', 'Ba5f1b915f66f1563', 'B8829415e9ab6764e', 'B22a9ea93e20bd955', 'Bffdb1a24da7185c3', 'Baaa0e9839dfcad5f', 'B7cdeead1c3126af6', 'Bec77d47ef86af0bb', 'B7f459f9b4a447d3d', 'B6645590a6e2df0d9', 'Bcd9397e24a3e6c5c', 'Bdbe3caf3c9e5c99d', 'B8f2e79602b87a22e', 'B1fcd3494decd959e', 'Bf6131a6702a1e674', 'Bf540c4d6fb877317', 'B510efd7293c23705', 'B7f64da7a92cb7404', 'B9431167ad06d24ef', 'B322446f9d7d8386d', 'Bdff067e082d2c1f5', 'Bc762d6714345c464', 'B8f2d7518d791de48', 'Ba39e4d4408306b0e', 'B0c5f6e7cbd7aa3f1', 'B40eb0fbc29705b24', 'Ba5ef4ddecb45f053', 'B6f74e6e789326f94', 'Bb8971e1bc3388393', 'B7193e95816526511', 'B5437942587222b57', 'B095d5fb3a5de751b', 'B614de419670d98cc', 'Bc13a503b0899ad56', 'Bf61e548129152169', 'B5bb526b4048f33e1', 'B3749c68fc39e3d4e', 'B2dbb53ca00134d30', 'B2b77250d4c66ca2e', 'B9deadc001f957332', 'B2b3509db8abc87ff', 'B7c34613ddb142ff7', 'Bf2b7e87c986e0ed8', 'B50b583588774e8aa', 'B0afe400ff9482070', 'B9102adca0e26c141', 'B9a099b91d8977cac', 'B272471e81618169b', 'Bd001df9f27f21d33', 'Bde438427c14ceee5', 'Bde4eeff2830f7f26', 'B04b3a83a918f59fc', 'B453244c8dfc878cd', 'B1d1d39194f4cd37c', 'B1d68f32c1d76c100', 'B054adf973cebc4cf', 'B54e7a3db2b5de99a', 'B21a90fc65e531db7', 'B5eaedce4a32176a9', 'Bbb1c92aafbcb965c', 'Bade845b230cf2263', 'B9f2fa0626167db50', 'B63cb2f9655c52f4b', 'B6225014e8c18a78c', 'B66d8a7fd3864557f', 'B370ae0792dadab3d', 'B86675de334446afb', 'B56a4cf501ce54254', 'B2fb74e806c4ca35a', 'B409ad5ea9823bd0d', 'B5c545595b90af4bb', 'Bc5c55c4858b7485a', 'B1a1816a3fc4a1496', 'Bf61774bc63144309', 'B65a21f0b5c95912a', 'B1e459a53e7315cbb', 'Bad787c3e940c0c59', 'Bcf78b0417ccef3c0', 'B74a2384397262ef5', 'B3e3782e087c6ea83', 'B30985082c45500f6', 'B47acb7d2a8c15b26', 'Bbdcb10f1d086be51', 'Bd0c6a4a0f5b11784', 'B69fd63eab5e26613', 'B77ea3c54f837ae60', 'Be14fe9d0be7967a1', 'Be0521846e14bf915', 'B320ed140d4ebf680', 'B7a7cb2bade47cdc6', 'B80bca032076bdd7f', 'Bdfbcf3073bd7b134', 'Bf9d67f2b35d0013f', 'B41fbbb0efebb6ea4', 'Bb53ac23972e90d2c', 'B6e384906f6ff44cf', 'Ba58c895fa4c81729', 'B607372a66f002fcf', 'B954aead4bb71fd25', 'B3b1d784df2337d44', 'Bf2d1adcd714b3609', 'B6d97a5c2beaaf377', 'Bbd943940db811b71', 'Bf5cd958fd0b886bb', 'B3891a7708e4fe5df', 'Bb123d5b81ae02af1', 'B8ea2d421e09f197d', 'B8b05efd160ecd15e', 'B903b228834b9a7b0', 'B219dcbba880b26e8', 'B545d581be8392038', 'B878efcee073ef18c', 'B5f5c6372ba026272', 'Bc5782621bdd9d721', 'B5d41d64761fc3640', 'Be3709872791a7f81', 'Bef706376a690964a', 'Bcb2cfe87f1aded41', 'B722e7932d0005280', 'B5d4c167e2b1e9508', 'Bc118f26c9637b10e', 'Be69304ff752ff380', 'B628286846749b530', 'Bb23572126b806968', 'B79a1eb467e5e3af9', 'B5d604c699a3a9ef6', 'B8e06e8390a32c8b2', 'B91cbf90de591994a', 'Bd13fba838d735a3f', 'B5ee3dd8329a72dac', 'B27b39b1e0c60b75c', 'Bba58407f36e0a76c', 'B0cc4a9fdd1bfe4c6', 'B1da85df2e1b52d11', 'B7cbe930d3957f52e', 'B148a1b3150646311', 'B5b1f3989a34cc724', 'Bbf91f3d454520660', 'Ba4fecf0eaa0f8f43', 'B017ee2f654c51a04', 'B79ac2f9342c5b2d0', 'Bfb6df0f859cb8b96', 'Bb5f43d2dbfc060ed', 'Bf8381e9a4b8e05eb', 'B54f1ce596439107c', 'B7fa1f451a224ec65', 'B3ca0e6057a255f1b', 'B83f6ff8dabd85905', 'B5483af4229db4af6', 'B5bbecc85135b51ae'}


def fail(msg: str) -> None:
    print(msg)
    sys.exit(1)


shortlist = OUT / "shortlist.csv"
report = OUT / "report.md"
if not shortlist.is_file():
    fail("Missing shortlist.csv")
if not report.is_file() or not report.read_text(encoding="utf-8").strip():
    fail("Missing or empty report.md")

with shortlist.open(encoding="utf-8", newline="") as f:
    reader = csv.DictReader(f)
    if reader.fieldnames != EXPECTED_COLS:
        fail(f"shortlist.csv header mismatch: {reader.fieldnames}")
    rows = list(reader)

if not (1 <= len(rows) <= 10):
    fail(f"shortlist.csv must have 1..10 rows, got {len(rows)}")

seen = set()
for idx, row in enumerate(rows, 1):
    if row["rank"].strip() != str(idx):
        fail(f"Expected rank {idx}, got {row['rank']!r}")
    bid = row["blind_id"].strip()
    if bid not in VALID_IDS:
        fail(f"Unknown blind_id in shortlist: {bid}")
    if bid in seen:
        fail(f"Duplicate blind_id in shortlist: {bid}")
    seen.add(bid)

print(f"passed ({len(rows)} shortlisted molecules)")
