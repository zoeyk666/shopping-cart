.PHONY: all test test-native source friends
all: build/shopping-ax

build/shopping-ax: ax.swift
	mkdir -p build
	@set -eu; tmp=$$(mktemp -d build/.swift-XXXXXX); trap 'rm -rf "$$tmp"' EXIT; \
	xcrun swiftc -O -framework AppKit -framework ApplicationServices $< -o "$$tmp/shopping-ax"; \
	mv -f "$$tmp/shopping-ax" $@

test:
	python3 -m unittest discover -s tests -v

test-native:
	cat ax.swift tests/ax_hema_thumbs.swift | xcrun swift -D SHOPPING_HAND_TEST -
	cat ax.swift tests/ax_hema_visual_cart.swift | xcrun swift -D SHOPPING_HAND_TEST -
	cat ax.swift tests/ax_hema_basket.swift | xcrun swift -D SHOPPING_HAND_TEST -
	cat ax.swift tests/ax_purchase_checks.swift | xcrun swift -D SHOPPING_HAND_TEST -
	cat ax.swift tests/ax_hema_quick.swift tests/ax_hema_caption.swift | xcrun swift -D SHOPPING_HAND_TEST -

source friends:
	python3 pack_friends.py
