from dataclasses import dataclass


@dataclass
class Address:
    idx: str
    plon: str


saved_addresses: list[Address] = [
    Address(idx='142006_2.0014.80', plon='Burak pastewny'),
    Address(idx='143404_1.0052.208', plon='Czereśnia'),
]


if __name__ == "__main__":
    for address in saved_addresses:
        print(address)
