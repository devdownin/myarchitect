package com.acme;

import org.springframework.transaction.annotation.Transactional;

public interface OwnerRepository {

	@Transactional(readOnly = true)
	Owner findById(Integer id);
}
