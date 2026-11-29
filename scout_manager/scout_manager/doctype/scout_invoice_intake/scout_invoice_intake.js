frappe.ui.form.on("Scout Invoice Intake", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.purchase_invoice) {
			return;
		}

		if (["Needs Review", "Error", "Awaiting Info"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Create Purchase Invoice"), () => {
				frm.call("create_purchase_invoice").then((r) => {
					if (r.message) {
						frm.reload_doc();
						frappe.set_route("Form", "Purchase Invoice", r.message);
					}
				});
			});
		}

		// A Rejected intake is read again once its address is on a Supplier's contact.
		frm.add_custom_button(__("Read Again"), () => {
			frm.call("reprocess").then(() => {
				frappe.show_alert({ message: __("Reading queued"), indicator: "blue" });
			});
		});
	},
});
