package com.acme;

import org.springframework.transaction.annotation.Transactional;

@Transactional
public class OwnerService {

	@Transactional(readOnly = true)
	public Owner find(Integer id) {
		return null;
	}

	@Transactional
	private void internalSave(Owner owner) {
	}

	@Transactional
	@Deprecated
	public final void legacySave(Owner owner) {
	}
}
