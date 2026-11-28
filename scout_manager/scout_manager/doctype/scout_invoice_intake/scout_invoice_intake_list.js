frappe.listview_settings["Scout Invoice Intake"] = {
	get_indicator(doc) {
		const colors = {
			Received: "blue",
			"Awaiting Info": "orange",
			"Needs Review": "red",
			Created: "green",
			Rejected: "gray",
			Error: "red",
		};
		return [__(doc.status), colors[doc.status] || "gray", `status,=,${doc.status}`];
	},
};
